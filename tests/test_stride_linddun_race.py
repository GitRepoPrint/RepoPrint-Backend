"""O aviso do STRIDE/LINDDUN ao mesmo tempo que começa um DFD novo, com duas ligações à BD a sério (os outros testes usam uma)."""
import asyncio
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.config import settings
from app.models import AnalysisStage, Repository, User
from app.services import analysis_stages

pytestmark= pytest.mark.anyio

URL= "https://github.com/race/repo"


@pytest.fixture
async def engine(database):
    engine= create_async_engine(settings.database_url)
    yield engine
    await engine.dispose()


@pytest.fixture
async def stored(engine):
    """Uma pessoa com um repositório e o DFD concluído, guardados a sério (as duas ligações têm de os ver)."""
    async with AsyncSession(engine, expire_on_commit=False) as session:
        user= User(keycloak_sub=f"race-{uuid.uuid4()}", email=f"race-{uuid.uuid4()}@example.test")
        session.add(user)
        await session.flush()
        repository= Repository(user_id=user.id, url=URL, provider="github", name="race/repo")
        session.add(repository)
        await session.flush()
        now= datetime.now(timezone.utc)
        session.add(AnalysisStage(repository_id=repository.id, stage="dfd", status="completed", started_at=now, completed_at=now))
        await session.commit()
    yield user, repository.id
    async with AsyncSession(engine) as session:
        await session.execute(delete(AnalysisStage).where(AnalysisStage.repository_id== repository.id))
        await session.execute(delete(Repository).where(Repository.id== repository.id))
        await session.execute(delete(User).where(User.id== user.id))
        await session.commit()


async def test_a_report_waits_for_a_new_dfd_and_then_leaves_the_stage_pending(engine, stored):
    user, repository_id= stored
    async with AsyncSession(engine) as starting, AsyncSession(engine) as reporting:
        # O que `StageRun.begin` faz num DFD novo, ainda sem commit: o DFD passa a "running" e a etapa volta a "pending"
        now= datetime.now(timezone.utc)
        await starting.execute(
            insert(AnalysisStage)
            .values(repository_id=repository_id, stage="dfd", status="running", started_at=now)
            .on_conflict_do_update(constraint="uq_analysis_stages_repository_id_stage", set_={"status": "running", "started_at": now})
        )
        await starting.execute(delete(AnalysisStage).where(AnalysisStage.repository_id== repository_id, AnalysisStage.stage== "stride_linddun"))

        report= asyncio.create_task(analysis_stages.report(reporting, user, URL, "completed"))
        await asyncio.sleep(0.3)
        assert not report.done(), "o aviso devia esperar pelo DFD novo"

        await starting.commit()
        analysis= await asyncio.wait_for(report, timeout=5)

    assert analysis.stages["dfd"]== "running"
    assert analysis.stages["stride_linddun"]== "pending"
    async with AsyncSession(engine) as session:
        assert await session.scalar(select(AnalysisStage).where(AnalysisStage.repository_id== repository_id, AnalysisStage.stage== "stride_linddun")) is None
