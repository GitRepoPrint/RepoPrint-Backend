"""Falsos positivos STRIDE e LINDDUN. A análise corre no frontend; o backend só guarda o que as pessoas marcam."""
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.false_positive import FalsePositiveMixin
from app.db.session import get_session
from app.models import User
from app.routers.common import github_errors
from app.routers.teams import team_errors
from app.schemas.false_positive import FalsePositiveIn
from app.schemas.team import FalsePositiveOut
from app.services import audit, teams
from app.services.auth import get_current_user
from app.services.github import canonical_repo_url


def _repository_url(repository: str) -> str:
    with github_errors():
        return canonical_repo_url(repository)


def false_positives_router(kind: str, model: type[FalsePositiveMixin], body_model: type[FalsePositiveIn]) -> APIRouter:
    router= APIRouter(prefix=f"/{kind}/false-positives", tags=[kind])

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
            select(model).where(model.user_id== scope.owner_id, model.repository== scope.url).order_by(model.created_at)
        ))
        return await teams.describe_false_positives(session, user, rows)

    @router.post("", response_model=FalsePositiveOut, status_code=201)
    async def mark_false_positive(body: body_model, user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
        async with team_errors(session):
            scope= await teams.false_positive_scope(session, user, _repository_url(body.repository), body.shared)
        saved= await teams.save_false_positive(session, model, user, scope, body.threat, body.reason)
        audit.record(session, f"{kind}.false_positive_marked", user_id=user.id, details={"threat_id": body.threat.threat_id})
        [result]= await teams.describe_false_positives(session, user, [saved])
        await session.commit()
        return result

    @router.delete("/{false_positive_id}", status_code=204)
    async def remove_false_positive(false_positive_id: uuid.UUID, user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
        found= await session.get(model, false_positive_id)
        if found is None or not await teams.can_remove_false_positive(session, user, found):
            raise HTTPException(404, "Falso positivo não encontrado")
        audit.record(session, f"{kind}.false_positive_removed", user_id=user.id, details={"threat_id": found.threat_id})
        await session.delete(found)
        await session.commit()
        return Response(status_code=204)

    return router
