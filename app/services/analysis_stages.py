import asyncio
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AnalysisStage, Repository, User
from app.schemas.repository import STAGES, AnalysisOut

RUNNING= "running"
COMPLETED= "completed"
FAILED= "failed"
PENDING= "pending"
NEEDS_APP= "needs_app"
STALE_AFTER= timedelta(minutes=10)
#: o STRIDE e o LINDDUN correm no navegador sobre o DFD: é o frontend que avisa quando acabam (ver `report`)
STRIDE_LINDDUN= "stride_linddun"

SessionFactory= Callable[[], AbstractAsyncContextManager[AsyncSession]]


def bound(session: AsyncSession) -> SessionFactory:
    lock= asyncio.Lock()

    @asynccontextmanager
    async def open_session():
        async with lock:
            yield session

    return open_session


class StageRun:
    """`fresh`: o trabalho é feito agora. Falso quando o resultado vem da cache, e então um DFD não repõe o STRIDE/LINDDUN."""

    def __init__(self, open_session: SessionFactory, user: User | None, owner: str, repo: str, stage: str, fresh: bool= True):
        self.open_session= open_session
        self.user= user
        self.url= f"https://github.com/{owner}/{repo}".lower()
        self.stage= stage
        self.fresh= fresh
        self.repository_id: uuid.UUID | None= None

    async def begin(self) -> None:
        if self.user is None:
            return
        async with self.open_session() as session:
            try:
                self.repository_id= await session.scalar(select(Repository.id).where(Repository.user_id== self.user.id, Repository.url== self.url))
                if self.repository_id is None:
                    return
                now= datetime.now(timezone.utc)
                await session.execute(
                    insert(AnalysisStage)
                    .values(repository_id=self.repository_id, stage=self.stage, status=RUNNING, started_at=now)
                    .on_conflict_do_update(constraint="uq_analysis_stages_repository_id_stage", set_={"status": RUNNING, "started_at": now})
                )
                if self.stage== "dfd" and self.fresh:
                    # Um DFD novo: o STRIDE/LINDDUN que se avisou era sobre o anterior, por isso volta a "pending"
                    await session.execute(delete(AnalysisStage).where(AnalysisStage.repository_id== self.repository_id, AnalysisStage.stage== STRIDE_LINDDUN))
                await session.commit()
            except Exception:
                await session.rollback()
                self.repository_id= None

    async def end(self, ok: bool, status: str | None= None) -> None:
        if self.repository_id is None:
            return
        values: dict= {"status": status or (COMPLETED if ok else FAILED)}
        if ok:
            values["completed_at"]= datetime.now(timezone.utc)
        async with self.open_session() as session:
            try:
                await session.execute(update(AnalysisStage).where(AnalysisStage.repository_id== self.repository_id, AnalysisStage.stage== self.stage).values(**values))
                await session.commit()
            except Exception:
                await session.rollback()


@asynccontextmanager
async def tracked(open_session: SessionFactory, user: User | None, owner: str, repo: str, stage: str):
    run= StageRun(open_session, user, owner, repo, stage)
    await run.begin()
    try:
        yield
    except Exception:
        await run.end(False)
        raise
    await run.end(True)


async def mark_completed(open_session: SessionFactory, user: User | None, owner: str, repo: str, stage: str) -> None:
    run= StageRun(open_session, user, owner, repo, stage, fresh=False)
    await run.begin()
    await run.end(True)


async def mark_running(session: AsyncSession, repository_id: uuid.UUID, stages: tuple[str, ...]) -> None:
    now= datetime.now(timezone.utc)
    for stage in stages:
        await session.execute(
            insert(AnalysisStage)
            .values(repository_id=repository_id, stage=stage, status=RUNNING, started_at=now)
            .on_conflict_do_update(constraint="uq_analysis_stages_repository_id_stage", set_={"status": RUNNING, "started_at": now})
        )
    await session.commit()


async def report(session: AsyncSession, user: User, url: str, status: str) -> AnalysisOut | None:
    """O frontend avisa que o STRIDE e o LINDDUN acabaram (`completed`) ou falharam (`failed`) sobre o DFD do repositório.

    Devolve None se o repositório não for desta pessoa. Fica tudo como está se o DFD não estiver concluído (sem DFD não há
    análise, e a etapa continua "pending") ou se o STRIDE/LINDDUN já estiver concluído para este DFD: voltar a abrir a página
    não muda nada. Um DFD novo volta a pôr a etapa em "pending" (ver `StageRun.begin`)."""
    repository_id= await session.scalar(select(Repository.id).where(Repository.user_id== user.id, Repository.url== url))
    if repository_id is None:
        return None
    stage_of= lambda name: (AnalysisStage.repository_id== repository_id, AnalysisStage.stage== name)
    # A linha do DFD fica presa até ao commit: um DFD novo (`StageRun.begin`) muda essa linha antes de repor esta etapa, por
    # isso espera por este aviso, ou este aviso espera por ele e já o vê "running". Sem isto, entre ler e escrever, um DFD novo
    # podia ficar com a etapa "completed" sem ninguém o ter analisado.
    dfd= await session.scalar(select(AnalysisStage.status).where(*stage_of("dfd")).with_for_update())
    if dfd== COMPLETED and await session.scalar(select(AnalysisStage.status).where(*stage_of(STRIDE_LINDDUN)))!= COMPLETED:
        now= datetime.now(timezone.utc)
        values= {"status": status, "started_at": now, "completed_at": now if status== COMPLETED else None}
        await session.execute(
            insert(AnalysisStage)
            .values(repository_id=repository_id, stage=STRIDE_LINDDUN, **values)
            .on_conflict_do_update(constraint="uq_analysis_stages_repository_id_stage", set_=values)
        )
    await session.commit()
    return (await states(session, [repository_id]))[repository_id]


async def states(session: AsyncSession, repository_ids: list[uuid.UUID]) -> dict[uuid.UUID, AnalysisOut]:
    found= {repository_id: AnalysisOut() for repository_id in repository_ids}
    if not repository_ids:
        return found
    now= datetime.now(timezone.utc)
    for row in await session.scalars(select(AnalysisStage).where(AnalysisStage.repository_id.in_(repository_ids))):
        entry= found[row.repository_id]
        stale= row.status== RUNNING and now - row.started_at > STALE_AFTER
        if row.stage in entry.stages:
            entry.stages[row.stage]= FAILED if stale else row.status
        if row.completed_at and (entry.last_analysis_at is None or row.completed_at > entry.last_analysis_at):
            entry.last_analysis_at= row.completed_at
    return found
