import uuid

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from pymongo.errors import PyMongoError
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from app.models import Repository, User
from app.routers.history import UNAVAILABLE, optional_history_store
from app.schemas.repository import AnalysisOut, RepositoryIn, RepositoryOut, StrideLinddunReportIn
from app.services import analysis_stages, audit, background_analysis, github_oauth
from app.services.auth import get_current_user
from app.services.github import GitHubError, canonical_repo_url, fetch_repository, parse_repo_url
from app.services.github_oauth import GitHubOAuthError
from app.services.history.store import SnapshotStore

router= APIRouter(prefix="/repositories", tags=["repositories"])

RECONNECT= "A ligação ao GitHub deixou de ser válida. Liga a conta outra vez."
DUPLICATE= "Este repositório já está associado"
NOT_FOUND= "Repositório não encontrado"


@router.get("", response_model=list[RepositoryOut])
async def list_repositories(user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
    result= await session.scalars(select(Repository).where(Repository.user_id== user.id).order_by(Repository.created_at.desc(), Repository.id))
    repositories= list(result)
    analysis= await analysis_stages.states(session, [repository.id for repository in repositories])
    return [RepositoryOut.model_validate(repository).model_copy(update={"analysis": analysis[repository.id]}) for repository in repositories]


@router.post("", response_model=RepositoryOut, status_code=201)
async def associate(body: RepositoryIn, request: Request, background: BackgroundTasks, user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
    try:
        owner, repo= parse_repo_url(body.url)
    except GitHubError as error:
        raise HTTPException(error.status, error.message)
    token= None
    try:
        token= await github_oauth.user_token(session, user.id)
        info= await fetch_repository(owner, repo, token=token)
    except GitHubOAuthError as error:
        raise HTTPException(error.status, error.message)
    except GitHubError as error:
        if error.status== 401 and token:
            await github_oauth.drop_connection(session, user.id)
            raise HTTPException(409, RECONNECT)
        raise HTTPException(502 if error.status== 401 else error.status, error.message)
    except httpx.HTTPError:
        raise HTTPException(502, "Falha ao contactar o GitHub")

    url= f"https://github.com/{info['full_name']}".lower()
    existing= await session.scalar(select(Repository.id).where(Repository.user_id== user.id, Repository.url== url))
    if existing:
        raise HTTPException(409, DUPLICATE)
    repository= Repository(
        user_id=user.id,
        url=url,
        provider="github",
        name=info["full_name"],
        default_branch=info["default_branch"],
        is_private=info["private"],
    )
    session.add(repository)
    audit.record(session, "repository.associated", user_id=user.id, details={"repository": info["full_name"]})
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(409, DUPLICATE)
    await session.refresh(repository)
    await analysis_stages.mark_running(session, repository.id, ("git", "dfd"))
    analysis= await analysis_stages.states(session, [repository.id])
    full_owner, full_repo= info["full_name"].split("/", 1)
    background.add_task(background_analysis.run_initial, request.app.state.guard, user, full_owner, full_repo, info["private"])
    return RepositoryOut.model_validate(repository).model_copy(update={"analysis": analysis[repository.id]})


@router.put("/analysis/stride_linddun", response_model=AnalysisOut)
async def report_stride_linddun(body: StrideLinddunReportIn, user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
    """O frontend avisa que o STRIDE e o LINDDUN acabaram ou falharam. Só para repositórios associados à conta."""
    try:
        url= canonical_repo_url(body.repository)
    except GitHubError as error:
        raise HTTPException(error.status, error.message)
    analysis= await analysis_stages.report(session, user, url, body.status)
    if analysis is None:
        raise HTTPException(404, NOT_FOUND)
    return analysis


@router.delete("/{repository_id}", status_code=204)
async def remove(
    repository_id: uuid.UUID,
    user: User= Depends(get_current_user),
    session: AsyncSession= Depends(get_session),
    history_store: SnapshotStore | None= Depends(optional_history_store),
):
    result= await session.execute(delete(Repository).where(Repository.id== repository_id, Repository.user_id== user.id))
    if result.rowcount== 0:
        raise HTTPException(404, NOT_FOUND)
    if history_store is not None:
        # o histórico deste repositório vai com ele; se o MongoDB falhar o repositório fica (e o pedido pode repetir-se)
        try:
            await history_store.delete_for_repository(str(user.id), str(repository_id))
        except PyMongoError:
            await session.rollback()
            raise HTTPException(503, UNAVAILABLE)
    await session.commit()
    return Response(status_code=204)
