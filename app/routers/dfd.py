import asyncio
import json
from collections import Counter, deque
from dataclasses import dataclass
from typing import Awaitable, Callable, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session, get_sessionmaker
from app.models import User
from app.schemas.dfd import DfdGraph
from app.services import analysis_stages, github_app, submodules
from app.services.auth import optional_user
from app.services.code_fetcher import FetchResult, download_archive, fetch_repository_files
from app.services.dfd import build_dfd, parse_files
from app.services.dfd_schema import to_schema
from app.services.github import GitHubError, parse_repo_url
from app.services.github_app import GitHubAppError
from app.services.github_oauth import GitHubOAuthError
from app.services.guard import Lease

router= APIRouter(prefix="/dfd", tags=["dfd"])

Progress= Callable[[str, int, int], None]


def _analyse(fetched: FetchResult, group_by: str, progress: Progress | None= None) -> dict:
    parsed, failed= parse_files(fetched.files, (lambda done, total: progress("parsing", done, total)) if progress else None)
    if progress:
        progress("building", 0, 0)
    graph= build_dfd(parsed, group_by)
    graph["stats"]= {
        "files_parsed": len(parsed),
        "files_with_syntax_errors": sum(p.has_errors for p in parsed),
        "routes": sum(len(p.routes) for p in parsed),
        "flows": len(graph["flows"]),
        "languages": dict(Counter(p.language for p in parsed)),
        "unsupported_languages": failed,
        "files_found": fetched.candidates,
        "sampled": fetched.sampled,
        "listing_truncated": fetched.truncated,
        "fetch_method": fetched.method,
    }
    return graph


SubmoduleToken= Callable[[str, str], Awaitable[str | None]]


def _submodule_token(user: User | None) -> SubmoduleToken:
    async def resolve(owner: str, repo: str) -> str | None:
        if user is None:
            return None
        async with get_sessionmaker()() as session:
            return await github_app.private_token(session, user, owner, repo)

    return resolve


def _failure_reason(error: Exception) -> str:
    if isinstance(error, GitHubAppError):
        return submodules.APP_NOT_INSTALLED if error.code== github_app.NOT_INSTALLED else submodules.FAILED
    if isinstance(error, GitHubError):
        return {404: submodules.NOT_FOUND, 429: submodules.RATE_LIMITED}.get(error.status, submodules.FAILED)
    return submodules.FAILED


async def _attach_submodules(
    result: dict, found: list[submodules.Submodule], group_by: str, enabled: bool, token_for: SubmoduleToken | None,
) -> None:
    infos: list[dict]= []
    taken= 0
    for item in found:
        if item.reason or not enabled:
            infos.append(submodules.describe(item))
            continue
        if taken >= submodules.MAX_SUBMODULES:
            infos.append(submodules.describe(item, reason=submodules.OVER_LIMIT))
            continue
        taken+= 1
        try:
            token= await token_for(item.owner, item.repo) if token_for else None
            sub= await _analyse_repository(item.owner, item.repo, group_by, token=token, ref=item.sha)
        except (GitHubError, GitHubAppError, GitHubOAuthError, httpx.HTTPError) as error:
            infos.append(submodules.describe(item, reason=_failure_reason(error)))
            continue
        submodules.merge_submodule(result, sub, item)
        infos.append(submodules.describe(item, analyzed=True, files_parsed=sub["meta"]["stats"]["files_parsed"]))
    result["meta"]["stats"]["submodules"]= infos


async def _analyse_repository(
    owner: str, repo: str, group_by: str, progress: Progress | None= None, token: str | None= None,
    ref: str | None= None, submodules_on: bool= False, submodule_token: SubmoduleToken | None= None,
) -> dict:
    # `download_archive` é o plano B (e o único método com dfd_fetch_method="archive"): vai-se buscar aqui ao módulo, a cada chamada
    extra= {"token": token} if token else {}
    options= {}
    if ref:
        extra["ref"]= ref
        options["ref"]= ref
    fetched= await fetch_repository_files(
        owner, repo, progress=progress, token=token, archive_loader=lambda: download_archive(owner, repo, **extra), **options
    )
    graph= await asyncio.to_thread(_analyse, fetched, group_by, progress)
    result= to_schema(graph, owner, repo, group_by)
    if ref:
        result["repository"]["ref"]= ref
    found= submodules.find_submodules(fetched.gitlinks, fetched.gitmodules, owner)
    if found:
        await _attach_submodules(result, found, group_by, submodules_on, submodule_token)
    return result


def _remember(guard, key: tuple, result: dict) -> None:
    """Guarda o resultado na cache, salvo se uma linguagem ficou por ler por falha de descarga (rede, tempo esgotado): essa falha é
    passageira, e se ficasse na cache o repositório seria servido sem essa linguagem até a entrada expirar."""
    unsupported= result.get("meta", {}).get("stats", {}).get("unsupported_languages") or {}
    if any(str(reason).startswith("DownloadError") for reason in unsupported.values()):
        return
    guard.cache.set(key, result)


def _failure(error: Exception) -> tuple[int, str] | None:
    if isinstance(error, GitHubError):
        return error.status, error.message
    if isinstance(error, httpx.HTTPError):
        return 502, "Falha ao contactar o GitHub"
    return None


@dataclass
class _Admission:
    key: tuple
    owner: str
    repo: str
    group_by: str
    #: o resultado, se esta análise já se fez há pouco (e então não há vaga nem limite)
    cached: dict | None
    lease: Lease | None
    ref: str | None= None
    submodules: bool= False

    def options(self, user: User | None) -> dict:
        found: dict= {}
        if self.ref:
            found["ref"]= self.ref
        if self.submodules:
            found["submodules_on"]= True
            found["submodule_token"]= _submodule_token(user)
        return found


async def _admit(
    request: Request, url: str, group_by: str, user: User | None= None, ref: str | None= None, with_submodules: bool= False,
) -> _Admission:
    """O que vem antes de analisar: o endereço, a cache, o limite por cliente e a vaga. Falha com o código HTTP certo."""
    guard= request.app.state.guard
    try:
        owner, repo= parse_repo_url(url)
    except GitHubError as e:
        raise HTTPException(status_code=e.status, detail=e.message)
    if ref is not None and not submodules.valid_ref(ref):
        raise HTTPException(status_code=400, detail="Branch inválido")
    with_submodules= with_submodules and user is not None

    # O que já se analisou há pouco sai da cache: não custa nada, por isso não conta para o limite de ninguém
    key= (owner.lower(), repo.lower(), group_by)
    if ref or with_submodules:
        key= (*key, ref or "", with_submodules)
    private_key= ("private", str(user.id), *key) if user is not None else None
    # Com submódulos o resultado pode ter código privado de outros repositórios: nunca se partilha, é sempre por utilizador
    if not with_submodules:
        cached= guard.cache.get(key)
        if cached is not None:
            return _Admission(key, owner, repo, group_by, cached, None, ref, with_submodules)
    if private_key is not None:
        cached= guard.cache.get(private_key)
        if cached is not None:
            return _Admission(private_key, owner, repo, group_by, cached, None, ref, with_submodules)
    if with_submodules:
        key= private_key

    wait= guard.limiter.check(guard.client_id(request.client.host if request.client else None, request.headers.get("x-forwarded-for")))
    if wait > 0:
        raise HTTPException(status_code=429, detail="Demasiados pedidos: tente mais tarde", headers={"Retry-After": str(int(wait) + 1)})
    lease= await guard.lease()
    if lease is None:
        raise HTTPException(status_code=503, detail="Servidor ocupado: tente mais tarde", headers={"Retry-After": "10"})
    return _Admission(key, owner, repo, group_by, None, lease, ref, with_submodules)


async def resolve_private_token(user: User | None, session: AsyncSession, owner: str, repo: str) -> str | None:
    if user is None:
        return None
    try:
        return await github_app.private_token(session, user, owner, repo)
    except GitHubAppError as error:
        raise HTTPException(status_code=error.status, detail={"code": error.code, "message": error.message} if error.code else error.message)
    except GitHubOAuthError as error:
        raise HTTPException(status_code=error.status, detail=error.message)
    except (GitHubError, httpx.HTTPError) as error:
        status, detail= _failure(error)
        raise HTTPException(status_code=status, detail=detail)


async def _private_token(admission: _Admission, user: User | None, session: AsyncSession) -> str | None:
    token= await resolve_private_token(user, session, admission.owner, admission.repo)
    if token and admission.key[0] != "private":
        admission.key= ("private", str(user.id), *admission.key)
    return token


@router.get("", response_model=DfdGraph)
async def get_dfd(
    request: Request,
    url: str= Query(..., description="URL do repositório GitHub"),
    group_by: Literal["directory", "file"]= Query("directory", description="Granularidade dos processos"),
    ref: str | None= Query(None, description="Branch, tag ou commit (por defeito, o branch por defeito)"),
    submodules: bool= Query(False, description="Analisar também os submódulos (só com sessão)"),
    user: User | None= Depends(optional_user),
    session: AsyncSession= Depends(get_session),
):
    admission= await _admit(request, url, group_by, user, ref, submodules)
    if admission.cached is not None:
        await analysis_stages.mark_completed(get_sessionmaker(), user, admission.owner, admission.repo, "dfd")
        return admission.cached
    try:
        token= await _private_token(admission, user, session)
        async with analysis_stages.tracked(get_sessionmaker(), user, admission.owner, admission.repo, "dfd"):
            result= await _analyse_repository(admission.owner, admission.repo, group_by, token=token, **admission.options(user))
        _remember(request.app.state.guard, admission.key, result)
        return result
    except (GitHubError, httpx.HTTPError) as error:
        status, detail= _failure(error)
        raise HTTPException(status_code=status, detail=detail)
    finally:
        admission.lease.release()


def _result_event(result: dict) -> dict:
    """O resultado como o GET /dfd o devolve: passa pelo mesmo modelo, que acrescenta os campos vazios (`file`, `line`, `span`)."""
    return {"type": "result", "graph": DfdGraph.model_validate(result).model_dump(mode="json")}


def _line(event: dict) -> str:
    return json.dumps(event, default=str, separators=(",", ":")) + "\n"


@router.get("/stream")
async def stream_dfd(
    request: Request,
    url: str= Query(..., description="URL do repositório GitHub"),
    group_by: Literal["directory", "file"]= Query("directory", description="Granularidade dos processos"),
    ref: str | None= Query(None, description="Branch, tag ou commit (por defeito, o branch por defeito)"),
    submodules: bool= Query(False, description="Analisar também os submódulos (só com sessão)"),
    user: User | None= Depends(optional_user),
    session: AsyncSession= Depends(get_session),
):
    """A mesma análise do GET /dfd, em NDJSON (uma linha de JSON por evento), para o interface mostrar o avanço a sério:

        {"type":"progress","stage":"listing|downloading|parsing|building","done":N,"total":M}   (total 0: não se sabe)
        {"type":"result","graph":{...}}                                                          (o fim: o mesmo grafo do GET /dfd)
        {"type":"error","status":404,"detail":"..."}                                             (o fim, se a análise falhou)

    O que se recusa antes de começar (endereço mau, limite por cliente, servidor ocupado) é um erro HTTP normal."""
    admission= await _admit(request, url, group_by, user, ref, submodules)
    guard= request.app.state.guard

    if admission.cached is not None:
        await analysis_stages.mark_completed(get_sessionmaker(), user, admission.owner, admission.repo, "dfd")

        async def cached():
            yield _line(_result_event(admission.cached))

        return StreamingResponse(cached(), media_type="application/x-ndjson")

    try:
        token= await _private_token(admission, user, session)
    except BaseException:
        admission.lease.release()
        raise

    run= analysis_stages.StageRun(get_sessionmaker(), user, admission.owner, admission.repo, "dfd")
    await run.begin()

    async def events():
        loop= asyncio.get_running_loop()
        # Os avisos de avanço vêm de threads (descarregar e analisar correm fora do ciclo de eventos). A thread acrescenta-os a esta
        # fila já, e só avisa o ciclo de eventos para acordar: assim a ordem não depende de quando o ciclo corre cada aviso (o
        # resultado nunca passa à frente de um aviso que a thread já deu).
        pending: deque= deque()
        wake= asyncio.Event()
        final: list[dict]= []

        def progress(stage: str, done: int, total: int) -> None:
            pending.append({"type": "progress", "stage": stage, "done": done, "total": total})
            loop.call_soon_threadsafe(wake.set)

        async def work():
            try:
                result= await _analyse_repository(admission.owner, admission.repo, group_by, progress, token, **admission.options(user))
                _remember(guard, admission.key, result)
                final.append(_result_event(result))
            except (GitHubError, httpx.HTTPError) as error:
                status, detail= _failure(error)
                final.append({"type": "error", "status": status, "detail": detail})
            except Exception:
                final.append({"type": "error", "status": 500, "detail": "A análise falhou"})
            wake.set()

        task= asyncio.create_task(work())
        outcome= False
        try:
            while True:
                while pending:
                    yield _line(pending.popleft())
                if final:
                    outcome= final[0]["type"]== "result"
                    yield _line(final[0])
                    break
                wake.clear()
                if pending or final:
                    continue
                await wake.wait()
        finally:
            # o cliente desligou (ou acabou): pára-se o trabalho e devolve-se a vaga
            task.cancel()
            admission.lease.release()
            await run.end(outcome)

    return StreamingResponse(events(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
