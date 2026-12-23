import uuid
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pymongo.errors import PyMongoError
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.session import get_session
from app.models import Repository, Team, TeamInvite, TeamMember, TeamPermission, TeamRepository, TeamTransfer, User
from app.routers.history import UNAVAILABLE, get_history_service
from app.schemas.team import (
    AcceptInviteIn,
    CreatedInviteOut,
    GrantsIn,
    InviteOut,
    InvitePreviewOut,
    InviteTokenIn,
    MemberGrant,
    MemberOut,
    MembershipOut,
    OwnedTeamOut,
    ShareRepositoryIn,
    SharingIn,
    TeamIn,
    TeamRepositoryOut,
    TeamsOut,
    TransferIn,
    TransferOfferOut,
)
from app.services import audit, teams
from app.services.auth import get_current_user
from app.services.guard import RateLimiter
from app.services.history.service import HistoryService

router= APIRouter(tags=["teams"])

INVITE_LIMIT= 20
INVITE_WINDOW_SECONDS= 600


@asynccontextmanager
async def team_errors(session: AsyncSession):
    try:
        yield
    except teams.TeamError as error:
        await session.rollback()
        raise HTTPException(error.status, error.detail)


async def optional_history_service() -> HistoryService | None:
    return await get_history_service() if settings.history_configured else None


def limited(request: Request, user: User= Depends(get_current_user)) -> None:
    limiter= getattr(request.app.state, "invite_limiter", None)
    if limiter is None:
        limiter= request.app.state.invite_limiter= RateLimiter(INVITE_LIMIT, INVITE_WINDOW_SECONDS)
    wait= limiter.check(str(user.id))
    if wait > 0:
        raise HTTPException(429, "Demasiados pedidos: tente mais tarde", headers={"Retry-After": str(int(wait) + 1)})


async def owned_teams(session: AsyncSession, user: User) -> list[OwnedTeamOut]:
    owned= list(await session.scalars(select(Team).where(Team.owner_id== user.id).order_by(Team.created_at, Team.id)))
    ids= [team.id for team in owned]
    if not ids:
        return []
    result= {team.id: OwnedTeamOut(id=team.id, name=team.name, members=[], repositories=[], invites=[], transfer_to=None) for team in owned}
    members= await session.execute(
        select(TeamMember.team_id, TeamMember.id, User.name).join(User, User.id== TeamMember.user_id).where(TeamMember.team_id.in_(ids)).order_by(User.name, TeamMember.id)
    )
    for team_id, member_id, name in members:
        result[team_id].members.append(MemberOut(id=member_id, name=name))
    links= (await session.execute(
        select(TeamRepository, Repository).join(Repository, Repository.id== TeamRepository.repository_id).where(TeamRepository.team_id.in_(ids)).order_by(Repository.name)
    )).all()
    permissions: dict[uuid.UUID, list[MemberGrant]]= {link.id: [] for link, _ in links}
    for row in await session.scalars(select(TeamPermission).where(TeamPermission.team_repository_id.in_(list(permissions)))):
        permissions[row.team_repository_id].append(MemberGrant(member_id=row.member_id, git_stats=row.git_stats, threats=row.threats))
    for link, repository in links:
        result[link.team_id].repositories.append(TeamRepositoryOut(
            id=repository.id, name=repository.name, is_private=repository.is_private, share_history=link.share_history,
            stopped=link.stopped_at is not None, permissions=permissions[link.id],
        ))
    invites= select(TeamInvite).where(TeamInvite.team_id.in_(ids), TeamInvite.expires_at > func.now()).order_by(TeamInvite.expires_at)
    for invite in await session.scalars(invites):
        result[invite.team_id].invites.append(InviteOut(id=invite.id, expires_at=invite.expires_at))
    for transfer in await session.scalars(select(TeamTransfer).where(TeamTransfer.team_id.in_(ids))):
        result[transfer.team_id].transfer_to= transfer.member_id
    return list(result.values())


@router.get("/teams", response_model=TeamsOut)
async def list_teams(user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
    memberships= (await session.execute(
        select(Team.id, Team.name).join(TeamMember, TeamMember.team_id== Team.id).where(TeamMember.user_id== user.id).order_by(Team.name, Team.id)
    )).all()
    repositories= select(func.count()).select_from(TeamRepository).where(TeamRepository.team_id== Team.id).scalar_subquery()
    offers= (await session.execute(
        select(Team.id, Team.name, repositories)
        .join(TeamTransfer, TeamTransfer.team_id== Team.id)
        .join(TeamMember, TeamMember.id== TeamTransfer.member_id)
        .where(TeamMember.user_id== user.id)
    )).all()
    return TeamsOut(
        owned=await owned_teams(session, user),
        memberships=[MembershipOut(id=team_id, name=name) for team_id, name in memberships],
        offers=[TransferOfferOut(id=team_id, name=name, repositories=count) for team_id, name, count in offers],
        saves_analyses=settings.history_configured,
    )


@router.post("/teams", response_model=MembershipOut, status_code=201)
async def create_team(body: TeamIn, user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
    team= Team(name=body.name, owner_id=user.id)
    session.add(team)
    await session.flush()
    result= MembershipOut(id=team.id, name=team.name)
    audit.record(session, "team.created", user_id=user.id, details={"team_id": str(team.id)})
    await session.commit()
    return result


@router.patch("/teams/{team_id}", status_code=204)
async def rename_team(team_id: uuid.UUID, body: TeamIn, user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
    async with team_errors(session):
        team= await teams.owned_team(session, user, team_id)
    team.name= body.name
    await session.commit()
    return Response(status_code=204)


@router.delete("/teams/{team_id}", status_code=204)
async def delete_team(team_id: uuid.UUID, user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
    async with team_errors(session):
        team= await teams.owned_team(session, user, team_id, lock=True)
    await session.delete(team)
    await session.flush()
    await teams.forget_former_authors(session, user.id)
    audit.record(session, "team.deleted", user_id=user.id, details={"team_id": str(team_id)})
    await session.commit()
    return Response(status_code=204)


@router.post("/teams/{team_id}/repositories", status_code=204)
async def share_repository(team_id: uuid.UUID, body: ShareRepositoryIn, user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
    async with team_errors(session):
        team= await teams.owned_team(session, user, team_id, lock=True)
        repository= await teams.share_repository(
            session, user, team, body.repository_id, confirmed=body.confirmed, share_history=body.share_history, permissions=body.permissions
        )
    audit.record(session, "team.repository_shared", user_id=user.id, details={
        "team_id": str(team_id), "repository_id": str(repository.id), "private": repository.is_private, "rights_confirmed": body.confirmed,
    })
    await session.commit()
    return Response(status_code=204)


@router.patch("/teams/{team_id}/repositories/{repository_id}", status_code=204)
async def change_sharing(team_id: uuid.UUID, repository_id: uuid.UUID, body: SharingIn, user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
    async with team_errors(session):
        link= await teams.team_repository(session, await teams.owned_team(session, user, team_id), repository_id)
    link.share_history= body.share_history
    audit.record(session, "team.history_sharing_changed", user_id=user.id, details={"team_id": str(team_id), "repository_id": str(repository_id), "shared": body.share_history})
    await session.commit()
    return Response(status_code=204)


@router.delete("/teams/{team_id}/repositories/{repository_id}", status_code=204)
async def unshare_repository(team_id: uuid.UUID, repository_id: uuid.UUID, user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
    async with team_errors(session):
        link= await teams.team_repository(session, await teams.owned_team(session, user, team_id), repository_id)
    await session.delete(link)
    audit.record(session, "team.repository_removed", user_id=user.id, details={"team_id": str(team_id), "repository_id": str(repository_id)})
    await session.commit()
    return Response(status_code=204)


@router.put("/teams/{team_id}/members/{member_id}/permissions", status_code=204)
async def change_permissions(team_id: uuid.UUID, member_id: uuid.UUID, body: GrantsIn, user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
    async with team_errors(session):
        member= await teams.team_member(session, await teams.owned_team(session, user, team_id), member_id)
    await teams.apply_grants(session, team_id, member.id, body.permissions)
    audit.record(session, "team.permissions_changed", user_id=user.id, details={"team_id": str(team_id), "permissions": body.model_dump(mode="json")["permissions"]})
    await session.commit()
    return Response(status_code=204)


@router.delete("/teams/{team_id}/members/{member_id}", status_code=204)
async def remove_member(team_id: uuid.UUID, member_id: uuid.UUID, user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
    async with team_errors(session):
        team= await teams.owned_team(session, user, team_id)
        await teams.remove_member(session, team, await teams.team_member(session, team, member_id))
    audit.record(session, "team.member_removed", user_id=user.id, details={"team_id": str(team_id)})
    await session.commit()
    return Response(status_code=204)


@router.delete("/teams/{team_id}/membership", status_code=204)
async def leave_team(team_id: uuid.UUID, user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
    found= (await session.execute(
        select(Team, TeamMember).join(TeamMember, TeamMember.team_id== Team.id).where(Team.id== team_id, TeamMember.user_id== user.id)
    )).first()
    if found is None:
        raise HTTPException(404, "Equipa não encontrada")
    await teams.remove_member(session, *found)
    audit.record(session, "team.left", user_id=user.id, details={"team_id": str(team_id)})
    await session.commit()
    return Response(status_code=204)


@router.post("/teams/{team_id}/invites", response_model=CreatedInviteOut, status_code=201, dependencies=[Depends(limited)])
async def create_invite(team_id: uuid.UUID, body: GrantsIn, response: Response, user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
    async with team_errors(session):
        invite, token, pin= await teams.create_invite(session, await teams.owned_team(session, user, team_id), body.permissions)
    result= CreatedInviteOut(id=invite.id, expires_at=invite.expires_at, token=token, pin=pin)
    audit.record(session, "team.invite_created", user_id=user.id, details={"team_id": str(team_id)})
    await session.commit()
    response.headers["Cache-Control"]= "no-store"
    return result


@router.delete("/teams/{team_id}/invites/{invite_id}", status_code=204)
async def cancel_invite(team_id: uuid.UUID, invite_id: uuid.UUID, user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
    async with team_errors(session):
        team= await teams.owned_team(session, user, team_id)
    invite= await session.scalar(select(TeamInvite).where(TeamInvite.id== invite_id, TeamInvite.team_id== team.id))
    if invite is None:
        raise HTTPException(404, "Convite não encontrado")
    await session.delete(invite)
    audit.record(session, "team.invite_cancelled", user_id=user.id, details={"team_id": str(team_id)})
    await session.commit()
    return Response(status_code=204)


@router.post("/team-invites/preview", response_model=InvitePreviewOut, dependencies=[Depends(limited)])
async def preview_invite(body: InviteTokenIn, user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
    async with team_errors(session):
        invite, team= await teams.open_invite(session, user, body.token)
    return InvitePreviewOut(team=team.name, expires_at=invite.expires_at)


@router.post("/team-invites/accept", response_model=MembershipOut, dependencies=[Depends(limited)])
async def accept_invite(body: AcceptInviteIn, user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
    async with team_errors(session):
        team= await teams.accept_invite(session, user, body.token, body.pin)
    result= MembershipOut(id=team.id, name=team.name)
    audit.record(session, "team.joined", user_id=user.id, details={"team_id": str(team.id)})
    await session.commit()
    return result


@router.post("/teams/{team_id}/transfer", status_code=204)
async def offer_transfer(team_id: uuid.UUID, body: TransferIn, user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
    async with team_errors(session):
        team= await teams.owned_team(session, user, team_id, lock=True)
        member= await teams.team_member(session, team, body.member_id)
        private= await session.scalar(
            select(func.count()).select_from(TeamRepository).join(Repository, Repository.id== TeamRepository.repository_id)
            .where(TeamRepository.team_id== team.id, Repository.is_private)
        )
        if private and not body.confirmed:
            raise teams.TeamError(422, "Confirma que podes partilhar a análise dos repositórios privados", "confirmation_required")
    values= {"member_id": member.id, "rights_confirmed": body.confirmed, "created_at": func.now()}
    await session.execute(insert(TeamTransfer).values(team_id=team.id, **values).on_conflict_do_update(index_elements=["team_id"], set_=values))
    audit.record(session, "team.transfer_offered", user_id=user.id, details={"team_id": str(team_id), "rights_confirmed": body.confirmed})
    await session.commit()
    return Response(status_code=204)


@router.delete("/teams/{team_id}/transfer", status_code=204)
async def end_transfer(team_id: uuid.UUID, user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
    offer= await session.scalar(
        select(TeamTransfer)
        .join(Team, Team.id== TeamTransfer.team_id)
        .join(TeamMember, TeamMember.id== TeamTransfer.member_id)
        .where(TeamTransfer.team_id== team_id, (Team.owner_id== user.id) | (TeamMember.user_id== user.id))
    )
    if offer is None:
        raise HTTPException(404, "Proposta não encontrada")
    await session.delete(offer)
    audit.record(session, "team.transfer_ended", user_id=user.id, details={"team_id": str(team_id)})
    await session.commit()
    return Response(status_code=204)


@router.post("/teams/{team_id}/transfer/accept", status_code=204)
async def accept_transfer(
    team_id: uuid.UUID,
    user: User= Depends(get_current_user),
    session: AsyncSession= Depends(get_session),
    history: HistoryService | None= Depends(optional_history_service),
):
    try:
        async with team_errors(session):
            await teams.accept_transfer(session, user, team_id, history)
    except PyMongoError:
        raise HTTPException(503, UNAVAILABLE)
    audit.record(session, "team.transferred", user_id=user.id, details={"team_id": str(team_id)})
    await session.commit()
    return Response(status_code=204)
