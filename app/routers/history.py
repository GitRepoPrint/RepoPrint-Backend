import uuid
from contextlib import contextmanager
from functools import lru_cache

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pymongo import AsyncMongoClient
from pymongo.errors import PyMongoError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.session import get_session
from app.models import Repository, User
from app.routers import github as github_router
from app.schemas.history import RecordSnapshotIn, SnapshotDetailOut, SnapshotOut
from app.services import audit
from app.services.auth import get_current_user
from app.services.guard import RateLimiter
from app.services.history.codec import PayloadTooLarge
from app.services.history.crypto import HistoryCryptoError, HistoryNotConfigured, Keyring
from app.services.history.kinds import InvalidPart, WrongRepository
from app.services.history.service import HistoryService
from app.services.history.store import COLLECTION, MongoSnapshotStore

router= APIRouter(prefix="/repositories/{repository_id}/history", tags=["history"])

UNAVAILABLE= "O histórico não está disponível"
NOT_FOUND= "Registo não encontrado"
# O que se devolve quando algo falha por dentro nunca leva detalhes (endereços, chaves, conteúdo): ficam fora das respostas
UNREADABLE= "O registo não pôde ser lido"


# --- de onde vêm as análises --------------------------------------------------------------------------------------------
# As estatísticas do Git produz-as o servidor, com a mesma função que responde a GET /github/activity (a cache, o acesso a
# repositórios privados e a auditoria valem aqui também). O diagrama é que não: constrói-se no navegador (a configuração e o código
# juntam-se lá) e chega no corpo do pedido, onde é validado (ver app/services/history/kinds.py).


async def produce_git(request: Request, user: User, session: AsyncSession, repository: Repository) -> dict:
    return await github_router.get_activity(url=repository.url, user=user, session=session)


# --- dependências --------------------------------------------------------------------------------------------------------


async def owned_repository(
    repository_id: uuid.UUID, user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)
) -> Repository:
    """Só o dono vê o repositório; para os outros ele "não existe" (404, nunca 403: não se revela que existe)."""
    repository= await session.scalar(select(Repository).where(Repository.id== repository_id, Repository.user_id== user.id))
    if repository is None:
        raise HTTPException(404, "Repositório não encontrado")
    return repository


@lru_cache
def _mongo() -> AsyncMongoClient:
    return AsyncMongoClient(settings.mongo_url.get_secret_value(), serverSelectionTimeoutMS=3000, appname="repoprint-history")


async def optional_history_store() -> MongoSnapshotStore | None:
    """Para apagar e exportar não são precisas chaves (só se abre conteúdo cifrado ao ler um registo): basta haver MongoDB."""
    if not settings.mongo_url:
        return None
    return MongoSnapshotStore(_mongo()[settings.mongo_db][COLLECTION])


_indexed= False


async def get_history_service() -> HistoryService:
    """Sem MongoDB ou sem chaves o histórico não funciona (503): nunca se guarda nada sem cifrar."""
    global _indexed
    try:
        keyring= Keyring.from_settings(settings)
    except HistoryNotConfigured:
        raise HTTPException(503, UNAVAILABLE)
    store= MongoSnapshotStore(_mongo()[settings.mongo_db][COLLECTION])
    if not _indexed:
        with mongo_errors():
            await store.ensure_indexes()
        _indexed= True
    return HistoryService(
        store, keyring, retention_days=settings.history_retention_days,
        max_per_repo=settings.history_max_per_repo, max_payload_bytes=settings.history_max_payload_bytes,
        min_interval=timedelta(minutes=settings.history_min_interval_minutes),
    )


@contextmanager
def mongo_errors():
    try:
        yield
    except PyMongoError:
        raise HTTPException(503, UNAVAILABLE) from None


def _limiter(request: Request) -> RateLimiter:
    limiter= getattr(request.app.state, "history_limiter", None)
    if limiter is None:
        limiter= request.app.state.history_limiter= RateLimiter(settings.history_rate_limit, settings.history_rate_window_seconds)
    return limiter


def _ids(user: User, repository: Repository) -> tuple[str, str]:
    return str(user.id), str(repository.id)


# --- endpoints -----------------------------------------------------------------------------------------------------------


@router.post("/snapshots", response_model=SnapshotOut, status_code=201)
async def record_snapshot(
    body: RecordSnapshotIn,
    request: Request,
    response: Response,
    repository: Repository= Depends(owned_repository),
    user: User= Depends(get_current_user),
    service: HistoryService= Depends(get_history_service),
    session: AsyncSession= Depends(get_session),
):
    """Guarda a análise que o utilizador acabou de ver. Se já há uma recente do mesmo commit com tudo isto, devolve-a (200) em vez de repetir."""
    wait= _limiter(request).check(str(user.id))
    if wait > 0:
        raise HTTPException(429, "Demasiados pedidos: tente mais tarde", headers={"Retry-After": str(int(wait) + 1)})
    user_id, repository_id= _ids(user, repository)
    payloads= {"git": await produce_git(request, user, session, repository)}
    if body.dfd is not None:
        payloads["dfd"]= body.dfd
    try:
        with mongo_errors():
            record, created= await service.record(user_id, repository_id, repository.name, payloads)
    except (InvalidPart, WrongRepository):
        # sem pormenores: o que se recusa pode ter vindo de qualquer lado
        raise HTTPException(422, "A análise não pôde ser guardada: não tem a forma esperada ou é de outro repositório")
    except PayloadTooLarge:
        raise HTTPException(413, "A análise é demasiado grande para guardar")
    if created:
        audit.record(session, "history.created", user_id=user.id, details={"repository_id": repository_id, "snapshot_id": record.id, "parts": record.summary["parts"]})
        await session.commit()
    else:
        response.status_code= 200
    response.headers["Cache-Control"]= "no-store"
    return record


@router.get("/snapshots", response_model=list[SnapshotOut])
async def list_snapshots(
    response: Response,
    repository: Repository= Depends(owned_repository),
    user: User= Depends(get_current_user),
    service: HistoryService= Depends(get_history_service),
):
    with mongo_errors():
        records= await service.list(*_ids(user, repository))
    response.headers["Cache-Control"]= "no-store"
    return records


@router.get("/snapshots/{snapshot_id}", response_model=SnapshotDetailOut)
async def open_snapshot(
    snapshot_id: uuid.UUID,
    response: Response,
    repository: Repository= Depends(owned_repository),
    user: User= Depends(get_current_user),
    service: HistoryService= Depends(get_history_service),
    session: AsyncSession= Depends(get_session),
):
    user_id, repository_id= _ids(user, repository)
    try:
        with mongo_errors():
            opened= await service.open(user_id, repository_id, str(snapshot_id))
    except (HistoryCryptoError, PayloadTooLarge):
        raise HTTPException(500, UNREADABLE)
    if opened is None:
        raise HTTPException(404, NOT_FOUND)
    audit.record(session, "history.read", user_id=user.id, details={"repository_id": repository_id, "snapshot_id": opened.record.id})
    await session.commit()
    response.headers["Cache-Control"]= "no-store"
    return SnapshotDetailOut(**SnapshotOut.model_validate(opened.record).model_dump(), payload=opened.payload)


@router.delete("/snapshots/{snapshot_id}", status_code=204)
async def delete_snapshot(
    snapshot_id: uuid.UUID,
    repository: Repository= Depends(owned_repository),
    user: User= Depends(get_current_user),
    service: HistoryService= Depends(get_history_service),
    session: AsyncSession= Depends(get_session),
):
    user_id, repository_id= _ids(user, repository)
    with mongo_errors():
        deleted= await service.delete(user_id, repository_id, str(snapshot_id))
    if not deleted:
        raise HTTPException(404, NOT_FOUND)
    audit.record(session, "history.deleted", user_id=user.id, details={"repository_id": repository_id, "snapshot_id": str(snapshot_id)})
    await session.commit()
    return Response(status_code=204)
