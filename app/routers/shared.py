import uuid

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from app.models import User
from app.routers.history import NOT_FOUND, UNREADABLE, get_history_service, mongo_errors
from app.routers.teams import team_errors
from app.schemas.history import SnapshotDetailOut, SnapshotOut
from app.schemas.team import SharedAnalysisOut, SharedHistoryOut, SharedPermissionsOut, SharedRepositoryOut
from app.services import audit, teams
from app.services.auth import get_current_user
from app.services.history.codec import PayloadTooLarge
from app.services.history.crypto import HistoryCryptoError
from app.services.history.service import HistoryService
from app.services.history.store import SnapshotRecord
from app.services.teams import SharedRepository

router= APIRouter(prefix="/shared/repositories", tags=["shared"])


def described(shared: SharedRepository) -> dict:
    return SharedRepositoryOut(
        id=shared.repository.id, name=shared.repository.name, is_private=shared.repository.is_private, teams=shared.teams,
        permissions=SharedPermissionsOut(git_stats=shared.git_stats, threats=shared.threats), history=bool(shared.history_parts),
    ).model_dump()


def parts_of(record: SnapshotRecord) -> set[str]:
    return set(record.summary.get("parts", []))


def limited_to(record: SnapshotRecord, allowed: set[str]) -> dict:
    kept= [name for name in record.summary.get("parts", []) if name in allowed]
    return {**SnapshotOut.model_validate(record).model_dump(), "summary": {"parts": kept, **{name: record.summary[name] for name in kept}}}


async def opened(session: AsyncSession, user: User, shared: SharedRepository, service: HistoryService, snapshot_id: str, allowed: set[str]) -> SnapshotDetailOut:
    repository= shared.repository
    try:
        with mongo_errors():
            found= await service.open(str(repository.user_id), str(repository.id), snapshot_id)
    except (HistoryCryptoError, PayloadTooLarge):
        raise HTTPException(500, UNREADABLE)
    if found is None or not parts_of(found.record) & allowed:
        raise HTTPException(404, NOT_FOUND)
    audit.record(session, "team.analysis_read", user_id=user.id, details={"repository_id": str(repository.id), "snapshot_id": found.record.id})
    await session.commit()
    return SnapshotDetailOut(**limited_to(found.record, allowed), payload={name: value for name, value in found.payload.items() if name in allowed})


async def with_history(session: AsyncSession, user: User, repository_id: uuid.UUID) -> SharedRepository:
    async with team_errors(session):
        shared= await teams.readable(session, user.id, repository_id)
    if not shared.history_parts:
        raise HTTPException(404, NOT_FOUND)
    return shared


@router.get("", response_model=list[SharedRepositoryOut])
async def list_shared(user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
    return [described(shared) for shared in await teams.shared_with(session, user.id)]


@router.get("/{repository_id}", response_model=SharedAnalysisOut)
async def latest_analysis(
    repository_id: uuid.UUID,
    response: Response,
    user: User= Depends(get_current_user),
    session: AsyncSession= Depends(get_session),
    service: HistoryService= Depends(get_history_service),
):
    async with team_errors(session):
        shared= await teams.readable(session, user.id, repository_id)
    info, allowed= described(shared), shared.parts
    with mongo_errors():
        records= await service.list(str(shared.repository.user_id), str(repository_id))
    latest= next((record for record in records if allowed<= parts_of(record)), None) or next((record for record in records if allowed & parts_of(record)), None)
    response.headers["Cache-Control"]= "no-store"
    return {**info, "snapshot": await opened(session, user, shared, service, latest.id, allowed) if latest else None}


@router.get("/{repository_id}/history", response_model=SharedHistoryOut)
async def shared_history(
    repository_id: uuid.UUID,
    response: Response,
    user: User= Depends(get_current_user),
    session: AsyncSession= Depends(get_session),
    service: HistoryService= Depends(get_history_service),
):
    shared= await with_history(session, user, repository_id)
    allowed= shared.history_parts
    with mongo_errors():
        records= await service.list(str(shared.repository.user_id), str(repository_id))
    response.headers["Cache-Control"]= "no-store"
    return {**described(shared), "snapshots": [limited_to(record, allowed) for record in records if parts_of(record) & allowed]}


@router.get("/{repository_id}/history/{snapshot_id}", response_model=SharedAnalysisOut)
async def shared_snapshot(
    repository_id: uuid.UUID,
    snapshot_id: uuid.UUID,
    response: Response,
    user: User= Depends(get_current_user),
    session: AsyncSession= Depends(get_session),
    service: HistoryService= Depends(get_history_service),
):
    shared= await with_history(session, user, repository_id)
    allowed= shared.history_parts
    info= described(shared)
    response.headers["Cache-Control"]= "no-store"
    return {**info, "permissions": {"git_stats": "git" in allowed, "threats": "dfd" in allowed}, "snapshot": await opened(session, user, shared, service, str(snapshot_id), allowed)}
