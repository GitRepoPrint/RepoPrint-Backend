"""Falsos positivos LINDDUN. A análise corre no frontend (src/linddun); o backend só guarda o que as pessoas marcam."""
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from app.linddun.models import LinddunFalsePositive
from app.linddun.schemas import LinddunFalsePositiveIn
from app.models import User
from app.routers.teams import team_errors
from app.schemas.team import FalsePositiveOut
from app.services import audit, teams
from app.services.auth import get_current_user
from app.services.github import GitHubError, canonical_repo_url

router= APIRouter(prefix="/linddun/false-positives", tags=["linddun"])


def _repository_url(repository: str) -> str:
    """O repositório sempre escrito da mesma forma, como em `repositories.url`."""
    try:
        return canonical_repo_url(repository)
    except GitHubError as error:
        raise HTTPException(error.status, error.message)


@router.get("", response_model=list[FalsePositiveOut])
async def list_false_positives(
    repository: str= Query(max_length=500),
    shared: uuid.UUID | None= None,
    user: User= Depends(get_current_user),
    session: AsyncSession= Depends(get_session),
):
    async with team_errors(session):
        scope= await teams.false_positive_scope(session, user, _repository_url(repository), shared)
    rows= list(await session.scalars(
        select(LinddunFalsePositive)
        .where(LinddunFalsePositive.user_id== scope.owner_id, LinddunFalsePositive.repository== scope.url)
        .order_by(LinddunFalsePositive.created_at)
    ))
    return await teams.describe_false_positives(session, user, rows)


@router.post("", response_model=FalsePositiveOut, status_code=201)
async def mark_false_positive(body: LinddunFalsePositiveIn, user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
    async with team_errors(session):
        scope= await teams.false_positive_scope(session, user, _repository_url(body.repository), body.shared)
    saved= await teams.save_false_positive(session, LinddunFalsePositive, user, scope, body.threat, body.reason)
    audit.record(session, "linddun.false_positive_marked", user_id=user.id, details={"threat_id": body.threat.threat_id})
    [result]= await teams.describe_false_positives(session, user, [saved])
    await session.commit()
    return result


@router.delete("/{false_positive_id}", status_code=204)
async def remove_false_positive(false_positive_id: uuid.UUID, user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
    found= await session.get(LinddunFalsePositive, false_positive_id)
    if found is None or not await teams.can_remove_false_positive(session, user, found):
        raise HTTPException(404, "Falso positivo não encontrado")
    audit.record(session, "linddun.false_positive_removed", user_id=user.id, details={"threat_id": found.threat_id})
    await session.delete(found)
    await session.commit()
    return Response(status_code=204)
