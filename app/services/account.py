from sqlalchemy import delete, inspect, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    ActivityMetrics,
    AnalysisRun,
    AnalysisStage,
    AuditLog,
    ChatConversation,
    ChatMessage,
    DfdGraph,
    FalsePositiveFeedback,
    GitHubInstallation,
    LinddunFalsePositive,
    Repository,
    StrideFalsePositive,
    Team,
    TeamInvite,
    TeamMember,
    TeamPermission,
    TeamRepository,
    TeamTransfer,
    ThreatFinding,
    User,
    UserAvatar,
    UserOAuth,
)
from app.services import audit, avatars, github_oauth, keycloak_admin
from app.services.history.store import SnapshotStore

SECRET_COLUMNS= {"access_token", "refresh_token", "token_hash", "pin_hash"}


def row_dict(row) -> dict:
    columns= inspect(type(row)).mapper.column_attrs
    return {column.key: getattr(row, column.key) for column in columns if column.key not in SECRET_COLUMNS}


async def rows(session: AsyncSession, model, condition) -> list[dict]:
    return [row_dict(row) for row in await session.scalars(select(model).where(condition))]


async def export_user_data(session: AsyncSession, user: User, history_store: SnapshotStore | None= None) -> dict:
    repositories= await rows(session, Repository, Repository.user_id == user.id)
    repository_ids= [repository["id"] for repository in repositories]
    runs= await rows(session, AnalysisRun, (AnalysisRun.user_id == user.id) | AnalysisRun.repository_id.in_(repository_ids))
    run_ids= [run["id"] for run in runs]
    team_ids= list(await session.scalars(select(Team.id).where(Team.owner_id == user.id)))
    member_ids= list(await session.scalars(select(TeamMember.id).where(TeamMember.user_id == user.id)))
    conversations= await rows(session, ChatConversation, ChatConversation.user_id == user.id)
    conversation_ids= [conversation["id"] for conversation in conversations]
    return {
        "account": row_dict(user),
        "linked_accounts": await rows(session, UserOAuth, UserOAuth.user_id == user.id),
        "github_installations": await rows(session, GitHubInstallation, GitHubInstallation.user_id == user.id),
        "teams_owned": await rows(session, Team, Team.owner_id == user.id),
        "team_memberships": await rows(session, TeamMember, TeamMember.user_id == user.id),
        "team_repositories": await rows(session, TeamRepository, TeamRepository.team_id.in_(team_ids)),
        "team_permissions": await rows(session, TeamPermission, TeamPermission.member_id.in_(member_ids)),
        "team_invites": await rows(session, TeamInvite, TeamInvite.team_id.in_(team_ids)),
        "team_transfers": await rows(session, TeamTransfer, TeamTransfer.team_id.in_(team_ids) | TeamTransfer.member_id.in_(member_ids)),
        "repositories": repositories,
        "analysis_stages": await rows(session, AnalysisStage, AnalysisStage.repository_id.in_(repository_ids)),
        "analysis_runs": runs,
        "activity_metrics": await rows(session, ActivityMetrics, ActivityMetrics.analysis_run_id.in_(run_ids)),
        "dfd_graphs": await rows(session, DfdGraph, DfdGraph.analysis_run_id.in_(run_ids)),
        "threat_findings": await rows(session, ThreatFinding, ThreatFinding.analysis_run_id.in_(run_ids)),
        "false_positive_feedbacks": await rows(session, FalsePositiveFeedback, FalsePositiveFeedback.user_id == user.id),
        "linddun_false_positives": await rows(session, LinddunFalsePositive, (LinddunFalsePositive.user_id == user.id) | (LinddunFalsePositive.author_id == user.id)),
        "stride_false_positives": await rows(session, StrideFalsePositive, (StrideFalsePositive.user_id == user.id) | (StrideFalsePositive.author_id == user.id)),
        "chat_conversations": conversations,
        "chat_messages": await rows(session, ChatMessage, ChatMessage.conversation_id.in_(conversation_ids)),
        "audit_logs": await rows(session, AuditLog, AuditLog.user_id == user.id),
        # só os metadados e o resumo de cada registo do histórico: o conteúdo cifrado fica de fora e abre-se pelo próprio histórico
        "history_snapshots": await history_store.export_for_user(str(user.id)) if history_store is not None else [],
        "photo_jpeg_base64": await avatars.base64_of(session, user),
    }


async def delete_account(session: AsyncSession, sub: str, history_store: SnapshotStore | None= None) -> None:
    user_id= await session.scalar(select(User.id).where(User.keycloak_sub == sub))
    if user_id and history_store is not None:
        # primeiro o histórico: se o MongoDB falhar, ainda não se apagou mais nada e o pedido pode repetir-se sem deixar registos órfãos
        await history_store.delete_for_user(str(user_id))
    if user_id:
        await github_oauth.revoke_stored(session, user_id)
    removed= await session.execute(delete(User).where(User.keycloak_sub == sub).returning(User.id))
    audit.record(session, "account.deleted", details={"had_account": removed.first() is not None})
    await session.commit()
    await keycloak_admin.delete_user(sub)
