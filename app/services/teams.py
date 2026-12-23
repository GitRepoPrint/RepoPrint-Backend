import hashlib
import hmac
import secrets
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import delete, exists, func, insert as plain_insert, literal, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.linddun.models import LinddunFalsePositive
from app.models import AnalysisStage, Repository, Team, TeamInvite, TeamMember, TeamPermission, TeamRepository, TeamTransfer, User
from app.schemas.team import Grant, MemberGrant
from app.services import github_oauth
from app.services.github import GitHubError, fetch_repository, parse_repo_url
from app.services.github_oauth import GitHubOAuthError
from app.services.history.service import HistoryService
from app.stride.models import StrideFalsePositive

INVITE_LIFETIME= timedelta(hours=1)
PIN_ATTEMPTS= 3
ACCESS_CHECK_SECONDS= 600
FALSE_POSITIVES= (StrideFalsePositive, LinddunFalsePositive)

_access_checked: dict[uuid.UUID, float]= {}


class TeamError(Exception):
    def __init__(self, status: int, message: str, code: str | None= None, **details):
        self.status= status
        self.detail= {"code": code, "message": message, **details} if code else message


@dataclass
class SharedRepository:
    repository: Repository
    teams: list[str]= field(default_factory=list)
    git_stats: bool= False
    threats: bool= False
    history_git_stats: bool= False
    history_threats: bool= False
    transferred: bool= True

    @property
    def parts(self) -> set[str]:
        return {name for name, allowed in (("git", self.git_stats), ("dfd", self.threats)) if allowed}

    @property
    def history_parts(self) -> set[str]:
        return {name for name, allowed in (("git", self.history_git_stats), ("dfd", self.history_threats)) if allowed}


async def shared_with(session: AsyncSession, user_id: uuid.UUID, repository_id: uuid.UUID | None= None) -> list[SharedRepository]:
    query= (
        select(Repository, Team.name, TeamRepository, TeamPermission)
        .join(TeamRepository, TeamRepository.repository_id== Repository.id)
        .join(Team, (Team.id== TeamRepository.team_id) & (Team.owner_id== Repository.user_id))
        .join(TeamMember, (TeamMember.team_id== Team.id) & (TeamMember.user_id== user_id))
        .outerjoin(TeamPermission, (TeamPermission.team_repository_id== TeamRepository.id) & (TeamPermission.member_id== TeamMember.id))
        .where(TeamRepository.stopped_at.is_(None))
        .order_by(Repository.name, Repository.id, Team.name)
    )
    if repository_id is not None:
        query= query.where(Repository.id== repository_id)
    found: dict[uuid.UUID, SharedRepository]= {}
    for repository, team, link, permission in await session.execute(query):
        shared= found.setdefault(repository.id, SharedRepository(repository))
        shared.teams.append(team)
        shared.transferred= shared.transferred and link.transferred
        if permission is not None:
            shared.git_stats|= permission.git_stats
            shared.threats|= permission.threats
            shared.history_git_stats|= permission.git_stats and link.share_history
            shared.history_threats|= permission.threats and link.share_history
    return list(found.values())


async def owner_lost_access(session: AsyncSession, repository: Repository) -> bool:
    checked= _access_checked.get(repository.id)
    if checked is not None and time.monotonic() - checked < ACCESS_CHECK_SECONDS:
        return False
    try:
        token= await github_oauth.user_token(session, repository.user_id)
        if token is None:
            return False
        await fetch_repository(*parse_repo_url(repository.url), token=token)
    except GitHubError as error:
        if error.status== 404:
            _access_checked.pop(repository.id, None)
            return True
        return False
    except (GitHubOAuthError, httpx.HTTPError):
        return False
    _access_checked[repository.id]= time.monotonic()
    return False


async def readable(session: AsyncSession, user_id: uuid.UUID, repository_id: uuid.UUID, part: str | None= None) -> SharedRepository:
    shared= next(iter(await shared_with(session, user_id, repository_id)), None)
    if shared is None or not shared.parts or (part is not None and part not in shared.parts):
        raise TeamError(404, "Repositório não encontrado")
    if not shared.transferred and await owner_lost_access(session, shared.repository):
        await session.execute(
            update(TeamRepository)
            .where(TeamRepository.repository_id== repository_id, TeamRepository.transferred.is_(False))
            .values(stopped_at=func.now())
        )
        await session.commit()
        return await readable(session, user_id, repository_id, part)
    return shared


@dataclass(frozen=True)
class FalsePositiveScope:
    owner_id: uuid.UUID
    url: str
    is_owner: bool


async def false_positive_scope(session: AsyncSession, user: User, url: str, shared_id: uuid.UUID | None) -> FalsePositiveScope:
    if shared_id is None:
        return FalsePositiveScope(user.id, url, True)
    shared= await readable(session, user.id, shared_id, "dfd")
    return FalsePositiveScope(shared.repository.user_id, shared.repository.url, False)


async def can_remove_false_positive(session: AsyncSession, user: User, found) -> bool:
    if found.user_id== user.id:
        return True
    if found.author_id != user.id:
        return False
    return any(
        shared.threats and shared.repository.user_id== found.user_id and shared.repository.url== found.repository
        for shared in await shared_with(session, user.id)
    )


async def describe_false_positives(session: AsyncSession, user: User, rows: list) -> list[dict]:
    others= {row.author_id for row in rows if row.user_id== user.id and row.author_id not in (None, user.id)}
    names= dict((await session.execute(select(User.id, User.name).where(User.id.in_(others)))).all()) if others else {}

    def describe(row) -> dict:
        owner= row.user_id== user.id
        if row.author_id== user.id:
            marked_by= "you"
        elif not owner:
            marked_by= "hidden"
        else:
            marked_by= "member" if row.author_id else "former_member"
        return {
            "id": row.id, "threat_id": row.threat_id, "component_id": row.component_id, "reason": row.reason,
            "marked_by": marked_by, "author": names.get(row.author_id) if owner else None, "can_undo": owner or marked_by== "you",
        }

    return [describe(row) for row in rows]


async def save_false_positive(session: AsyncSession, model, user: User, scope: FalsePositiveScope, threat, reason: str | None):
    values= {
        "component_name": threat.component_name, "file_path": threat.file_path,
        "source": threat.source, "target": threat.target, "reason": reason, "threat": threat.model_dump(mode="json"), "author_id": user.id,
    }
    key= {"user_id": scope.owner_id, "repository": scope.url, "threat_id": threat.threat_id, "component_id": threat.component_id}
    statement= insert(model).values(**key, **values).on_conflict_do_update(
        index_elements=list(key), set_=values, where=None if scope.is_owner else model.author_id== user.id,
    ).returning(model)
    saved= await session.scalar(statement, execution_options={"populate_existing": True})
    return saved or await session.scalar(select(model).filter_by(**key))


async def forget_former_authors(session: AsyncSession, owner_id: uuid.UUID) -> None:
    for model in FALSE_POSITIVES:
        still_member= exists().where(TeamMember.user_id== model.author_id, TeamMember.team_id== Team.id, Team.owner_id== owner_id)
        await session.execute(
            update(model)
            .where(model.user_id== owner_id, model.author_id != owner_id, ~still_member)
            .values(author_id=None)
            .execution_options(synchronize_session=False)
        )


async def owned_team(session: AsyncSession, user: User, team_id: uuid.UUID, *, lock: bool= False) -> Team:
    query= select(Team).where(Team.id== team_id, Team.owner_id== user.id)
    team= await session.scalar(query.with_for_update() if lock else query)
    if team is None:
        raise TeamError(404, "Equipa não encontrada")
    return team


async def team_repository(session: AsyncSession, team: Team, repository_id: uuid.UUID) -> TeamRepository:
    link= await session.scalar(select(TeamRepository).where(TeamRepository.team_id== team.id, TeamRepository.repository_id== repository_id))
    if link is None:
        raise TeamError(404, "Repositório não encontrado nesta equipa")
    return link


async def team_member(session: AsyncSession, team: Team, member_id: uuid.UUID) -> TeamMember:
    member= await session.scalar(select(TeamMember).where(TeamMember.team_id== team.id, TeamMember.id== member_id))
    if member is None:
        raise TeamError(404, "Membro não encontrado")
    return member


async def set_permission(session: AsyncSession, link_id: uuid.UUID, member_id: uuid.UUID, git_stats: bool, threats: bool) -> None:
    values= {"git_stats": git_stats, "threats": threats}
    await session.execute(
        insert(TeamPermission)
        .values(team_repository_id=link_id, member_id=member_id, **values)
        .on_conflict_do_update(index_elements=["team_repository_id", "member_id"], set_=values)
    )


async def apply_grants(session: AsyncSession, team_id: uuid.UUID, member_id: uuid.UUID, grants: list[Grant]) -> None:
    links= dict((await session.execute(select(TeamRepository.repository_id, TeamRepository.id).where(TeamRepository.team_id== team_id))).all())
    for grant in grants:
        if grant.repository_id in links:
            await set_permission(session, links[grant.repository_id], member_id, grant.git_stats, grant.threats)


async def share_repository(
    session: AsyncSession, user: User, team: Team, repository_id: uuid.UUID, *, confirmed: bool, share_history: bool, permissions: list[MemberGrant]
) -> Repository:
    repository= await session.scalar(select(Repository).where(Repository.id== repository_id, Repository.user_id== user.id))
    if repository is None:
        raise TeamError(404, "Repositório não encontrado")
    link= await session.scalar(select(TeamRepository).where(TeamRepository.team_id== team.id, TeamRepository.repository_id== repository.id))
    if link is not None and link.stopped_at is None:
        raise TeamError(409, "Este repositório já está na equipa", "already_shared")
    try:
        token= await github_oauth.user_token(session, user.id)
        info= await fetch_repository(*parse_repo_url(repository.url), token=token)
    except GitHubOAuthError as error:
        raise TeamError(error.status, error.message)
    except GitHubError as error:
        if error.status in (401, 404):
            raise TeamError(403, "O GitHub não te dá acesso a este repositório", "no_github_access")
        raise TeamError(error.status, error.message)
    except httpx.HTTPError:
        raise TeamError(502, "Falha ao contactar o GitHub")
    repository.is_private= info["private"]
    if repository.is_private and not confirmed:
        raise TeamError(422, "Confirma que podes partilhar a análise deste repositório", "confirmation_required")
    if link is None:
        link= TeamRepository(team_id=team.id, repository_id=repository.id)
        session.add(link)
    link.share_history= share_history
    link.rights_confirmed_at= datetime.now(timezone.utc) if confirmed else None
    link.stopped_at= None
    link.transferred= False
    await session.flush()
    members= set(await session.scalars(select(TeamMember.id).where(TeamMember.team_id== team.id)))
    for grant in permissions:
        if grant.member_id not in members:
            raise TeamError(404, "Membro não encontrado")
        await set_permission(session, link.id, grant.member_id, grant.git_stats, grant.threats)
    return repository


def _digest(*parts: str) -> bytes:
    return hashlib.sha256("\0".join(parts).encode()).digest()


async def create_invite(session: AsyncSession, team: Team, grants: list[Grant]) -> tuple[TeamInvite, str, str]:
    await session.execute(delete(TeamInvite).where(TeamInvite.team_id== team.id, TeamInvite.expires_at<= func.now()))
    known= set(await session.scalars(select(TeamRepository.repository_id).where(TeamRepository.team_id== team.id)))
    if any(grant.repository_id not in known for grant in grants):
        raise TeamError(404, "Repositório não encontrado nesta equipa")
    token= secrets.token_urlsafe(32)
    pin= f"{secrets.randbelow(1_000_000):06d}"
    invite= TeamInvite(
        team_id=team.id, token_hash=_digest(token), pin_hash=_digest(token, pin),
        grants=[grant.model_dump(mode="json") for grant in grants], failed_attempts=0, expires_at=datetime.now(timezone.utc) + INVITE_LIFETIME,
    )
    session.add(invite)
    await session.flush()
    return invite, token, pin


async def open_invite(session: AsyncSession, user: User, token: str, *, lock: bool= False) -> tuple[TeamInvite, Team]:
    query= select(TeamInvite, Team).join(Team, Team.id== TeamInvite.team_id).where(
        TeamInvite.token_hash== _digest(token), TeamInvite.expires_at > datetime.now(timezone.utc)
    )
    found= (await session.execute(query.with_for_update(of=TeamInvite) if lock else query)).first()
    if found is None:
        raise TeamError(404, "O convite já não é válido", "invite_invalid")
    invite, team= found
    if team.owner_id== user.id:
        raise TeamError(409, "Esta equipa é tua", "own_team")
    if await session.scalar(select(TeamMember.id).where(TeamMember.team_id== team.id, TeamMember.user_id== user.id)):
        raise TeamError(409, "Já és membro desta equipa", "already_member")
    return invite, team


async def accept_invite(session: AsyncSession, user: User, token: str, pin: str) -> Team:
    invite, team= await open_invite(session, user, token, lock=True)
    if not hmac.compare_digest(invite.pin_hash, _digest(token, pin)):
        invite.failed_attempts+= 1
        left= PIN_ATTEMPTS - invite.failed_attempts
        if left<= 0:
            await session.delete(invite)
        await session.commit()
        if left<= 0:
            raise TeamError(404, "O convite já não é válido", "invite_invalid")
        raise TeamError(403, "PIN errado", "wrong_pin", attempts_left=left)
    member= TeamMember(team_id=team.id, user_id=user.id)
    session.add(member)
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        raise TeamError(409, "Já és membro desta equipa", "already_member")
    await apply_grants(session, team.id, member.id, [Grant.model_validate(grant) for grant in invite.grants])
    await session.delete(invite)
    return team


async def remove_member(session: AsyncSession, team: Team, member: TeamMember) -> None:
    await session.delete(member)
    await session.flush()
    await forget_former_authors(session, team.owner_id)


async def _copied_repository(session: AsyncSession, source: Repository, owner_id: uuid.UUID) -> Repository:
    existing= await session.scalar(select(Repository).where(Repository.user_id== owner_id, Repository.url== source.url))
    if existing is not None:
        return existing
    copy= Repository(
        user_id=owner_id, url=source.url, provider=source.provider, name=source.name,
        default_branch=source.default_branch, is_private=source.is_private,
    )
    session.add(copy)
    await session.flush()
    columns= ["stage", "status", "started_at", "completed_at"]
    await session.execute(plain_insert(AnalysisStage).from_select(
        ["repository_id", *columns],
        select(literal(copy.id), *[getattr(AnalysisStage, name) for name in columns]).where(AnalysisStage.repository_id== source.id),
    ))
    return copy


async def _copy_false_positives(session: AsyncSession, source: Repository, owner_id: uuid.UUID) -> None:
    columns= ["author_id", "repository", "threat_id", "component_id", "component_name", "file_path", "source", "target", "reason", "threat", "created_at"]
    for model in FALSE_POSITIVES:
        rows= select(literal(owner_id), *[getattr(model, name) for name in columns]).where(model.user_id== source.user_id, model.repository== source.url)
        await session.execute(insert(model).from_select(["user_id", *columns], rows).on_conflict_do_nothing())


async def accept_transfer(session: AsyncSession, user: User, team_id: uuid.UUID, history: HistoryService | None) -> uuid.UUID:
    team= await session.scalar(select(Team).where(Team.id== team_id).with_for_update())
    member= await session.scalar(
        select(TeamMember).join(TeamTransfer, TeamTransfer.member_id== TeamMember.id).where(TeamTransfer.team_id== team_id, TeamMember.user_id== user.id)
    )
    if team is None or member is None:
        raise TeamError(404, "Proposta não encontrada")
    offer= await session.scalar(select(TeamTransfer).where(TeamTransfer.team_id== team_id))
    links= (await session.execute(
        select(TeamRepository, Repository).join(Repository, Repository.id== TeamRepository.repository_id).where(TeamRepository.team_id== team_id)
    )).all()
    if any(repository.is_private for _, repository in links) and not offer.rights_confirmed:
        raise TeamError(409, "O dono tem de confirmar outra vez que pode partilhar os repositórios privados", "confirmation_required")
    previous_owner= team.owner_id
    copied: list[tuple[str, str, str]]= []
    try:
        for link, source in links:
            target= await _copied_repository(session, source, user.id)
            await _copy_false_positives(session, source, user.id)
            if history is not None:
                await history.copy((str(previous_owner), str(source.id)), (str(user.id), str(target.id)), copied)
            link.repository_id= target.id
            link.transferred= True
            if source.is_private:
                link.rights_confirmed_at= offer.created_at
        await session.execute(delete(TeamInvite).where(TeamInvite.team_id== team_id))
        await session.delete(offer)
        await session.delete(member)
        team.owner_id= user.id
        session.add(TeamMember(team_id=team_id, user_id=previous_owner))
        await session.flush()
        await forget_former_authors(session, previous_owner)
        await forget_former_authors(session, user.id)
        await session.commit()
    except BaseException:
        await session.rollback()
        if history is not None:
            for snapshot in copied:
                await history.delete(*snapshot)
        raise
    return previous_owner
