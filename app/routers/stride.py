"""API endpoints for STRIDE security threat analysis."""
from typing import Any, Dict, Literal, Union

import httpx
from fastapi import APIRouter, HTTPException, Query, Request

from app.engines.stride import StrideEngine
from app.routers.dfd import _analyse_repository
from app.schemas.dfd import DfdGraph
from app.schemas.stride import StrideReport
from app.services.github import GitHubError, parse_repo_url

router = APIRouter(prefix="/stride", tags=["stride"])

_GITHUB_ERROR_MESSAGES_EN = {
    "URL não é válido": "Invalid URL",
    "Token do GitHub inválido": "Invalid GitHub token",
    "Repositório não encontrado ou privado": "Repository not found or private",
    "Repositório demasiado grande": "Repository too large",
    "Repositório vazio": "Empty repository",
    "Rate limit do GitHub excedido": "GitHub rate limit exceeded",
    "Falha ao contactar o GitHub": "Failed to contact GitHub",
}


def _to_english_error(message: str) -> str:
    if message in _GITHUB_ERROR_MESSAGES_EN:
        return _GITHUB_ERROR_MESSAGES_EN[message]
    if message.startswith("GitHub respondeu "):
        return f"GitHub responded with {message[len('GitHub respondeu '):]}"
    return message


@router.get("", response_model=StrideReport)
async def analyze_repository_stride(
    request: Request,
    url: str = Query(..., description="Public GitHub repository URL"),
    group_by: Literal["directory", "file"] = Query("directory", description="Granularity of processes"),
):
    """Generate repository DFD from GitHub and run STRIDE threat analysis."""
    guard = request.app.state.guard
    try:
        owner, repo = parse_repo_url(url)
    except GitHubError as e:
        raise HTTPException(status_code=e.status, detail=_to_english_error(e.message))

    key = (owner.lower(), repo.lower(), group_by)
    cached_dfd = guard.cache.get(key)
    engine = StrideEngine()

    # If DFD is already cached, reuse directly without redownloading
    if cached_dfd is not None:
        return engine.analyze(cached_dfd)

    wait = guard.limiter.check(
        guard.client_id(
            request.client.host if request.client else None,
            request.headers.get("x-forwarded-for"),
        )
    )
    if wait > 0:
        raise HTTPException(
            status_code=429,
            detail="Too many requests: please try again later",
            headers={"Retry-After": str(int(wait) + 1)},
        )

    lease = await guard.lease()
    if lease is None:
        raise HTTPException(
            status_code=503,
            detail="Server busy: please try again later",
            headers={"Retry-After": "10"},
        )

    try:
        dfd_graph = await _analyse_repository(owner, repo, group_by)
        guard.cache.set(key, dfd_graph)
        return engine.analyze(dfd_graph)
    except GitHubError as e:
        raise HTTPException(status_code=e.status, detail=_to_english_error(e.message))
    except httpx.HTTPError:
        raise HTTPException(status_code=502, detail="Failed to contact GitHub")
    finally:
        lease.release()


@router.post("/analyze", response_model=StrideReport)
async def analyze_custom_dfd(dfd: Union[DfdGraph, Dict[str, Any]]):
    """Directly analyze a DFD graph provided in the request body (JSON)."""
    if isinstance(dfd, DfdGraph):
        dfd_dict = dfd.model_dump(mode="json")
    else:
        dfd_dict = dfd
    engine = StrideEngine()
    return engine.analyze(dfd_dict)
