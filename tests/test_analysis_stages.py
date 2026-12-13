from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, update

from app.models import AnalysisStage, Repository, User
from app.routers import dfd as dfd_router, github as github_router
from app.services import account, analysis_stages

from test_auth import bearer, client, keycloak, make_token
from test_github_oauth import github_app, hub
from test_repositories import associate, headers

pytestmark= pytest.mark.anyio

URL= "https://github.com/o/r"


@pytest.fixture
def same_session(session, monkeypatch):
    factory= lambda: analysis_stages.bound(session)
    monkeypatch.setattr(github_router, "get_sessionmaker", factory)
    monkeypatch.setattr(dfd_router, "get_sessionmaker", factory)
    return session


async def listed(client):
    return (await client.get("/repositories", headers=headers())).json()


async def stage_rows(session):
    return list(await session.scalars(select(AnalysisStage)))


async def test_a_new_repository_starts_with_git_and_dfd_running(client, hub):
    hub.repos.private= False
    created= (await associate(client)).json()

    assert created["analysis"]== {"stages": {"git": "running", "dfd": "running", "stride_linddun": "pending"}, "last_analysis_at": None}
    assert (await listed(client))[0]["analysis"]== created["analysis"]


async def test_the_activity_run_marks_the_git_stage_completed(client, same_session, hub):
    hub.repos.private= False
    await associate(client, URL)

    response= await client.get("/github/activity", params={"url": URL}, headers=headers())

    analysis= (await listed(client))[0]["analysis"]
    assert response.status_code== 200
    assert analysis["stages"]== {"git": "completed", "dfd": "running", "stride_linddun": "pending"}
    assert analysis["last_analysis_at"] is not None


async def test_a_failed_activity_run_marks_the_stage_failed_and_keeps_no_date(client, same_session, hub):
    hub.repos.private= False
    await associate(client, URL)
    hub.repos.limited= True

    response= await client.get("/github/activity", params={"url": URL}, headers=headers())

    analysis= (await listed(client))[0]["analysis"]
    assert response.status_code>= 400
    assert analysis["stages"]["git"]== "failed"
    assert analysis["last_analysis_at"] is None


async def test_a_repository_that_is_not_associated_leaves_no_record(client, same_session, hub):
    hub.repos.private= False

    await client.get("/github/activity", params={"url": URL}, headers=headers())

    assert await stage_rows(same_session)== []


async def test_the_stage_is_running_while_the_work_is_in_progress(client, same_session, hub):
    hub.repos.private= False
    await associate(client, URL)
    user= await same_session.scalar(select(User))

    async with analysis_stages.tracked(analysis_stages.bound(same_session), user, "o", "r", "dfd"):
        assert (await listed(client))[0]["analysis"]["stages"]["dfd"]== "running"

    assert (await listed(client))[0]["analysis"]["stages"]["dfd"]== "completed"


async def test_an_error_inside_the_work_marks_the_stage_failed_and_is_raised_again(client, same_session, hub):
    hub.repos.private= False
    await associate(client, URL)
    user= await same_session.scalar(select(User))

    with pytest.raises(RuntimeError):
        async with analysis_stages.tracked(analysis_stages.bound(same_session), user, "o", "r", "dfd"):
            raise RuntimeError("boom")

    assert (await listed(client))[0]["analysis"]["stages"]["dfd"]== "failed"


async def test_a_cache_hit_counts_as_completed(client, same_session, hub):
    hub.repos.private= False
    await associate(client, URL)
    user= await same_session.scalar(select(User))

    await analysis_stages.mark_completed(analysis_stages.bound(same_session), user, "O", "R", "dfd")

    assert (await listed(client))[0]["analysis"]["stages"]["dfd"]== "completed"


async def test_an_anonymous_run_writes_nothing(client, same_session, hub):
    hub.repos.private= False
    await associate(client, URL)

    async with analysis_stages.tracked(analysis_stages.bound(same_session), None, "o", "r", "dfd"):
        pass

    assert [row.completed_at for row in await stage_rows(same_session)]== [None, None]


async def test_a_run_stuck_for_ten_minutes_reads_as_failed(client, same_session, hub):
    hub.repos.private= False
    await associate(client, URL)
    user= await same_session.scalar(select(User))
    async with analysis_stages.tracked(analysis_stages.bound(same_session), user, "o", "r", "dfd"):
        await same_session.execute(update(AnalysisStage).values(started_at=datetime.now(timezone.utc) - timedelta(minutes=11)))
        assert (await listed(client))[0]["analysis"]["stages"]["dfd"]== "failed"


async def test_running_again_keeps_the_previous_completion_date(client, same_session, hub):
    hub.repos.private= False
    await associate(client, URL)
    user= await same_session.scalar(select(User))
    await analysis_stages.mark_completed(analysis_stages.bound(same_session), user, "o", "r", "git")
    first= (await listed(client))[0]["analysis"]["last_analysis_at"]

    async with analysis_stages.tracked(analysis_stages.bound(same_session), user, "o", "r", "git"):
        analysis= (await listed(client))[0]["analysis"]

    assert analysis["stages"]["git"]== "running"
    assert analysis["last_analysis_at"]== first


async def test_the_export_includes_the_stages_and_deleting_the_repository_removes_them(client, same_session, hub):
    hub.repos.private= False
    created= (await associate(client, URL)).json()
    user= await same_session.scalar(select(User))
    await analysis_stages.mark_completed(analysis_stages.bound(same_session), user, "o", "r", "git")

    exported= await account.export_user_data(same_session, user)
    assert {row["stage"] for row in exported["analysis_stages"]}== {"git", "dfd"}

    await client.delete(f"/repositories/{created['id']}", headers=headers())
    assert await stage_rows(same_session)== []


async def stride_linddun_completed(session):
    repository_id= await session.scalar(select(Repository.id))
    now= datetime.now(timezone.utc)
    session.add(AnalysisStage(repository_id=repository_id, stage="stride_linddun", status="completed", started_at=now, completed_at=now))
    await session.commit()


async def test_a_new_dfd_puts_stride_linddun_back_to_pending(client, same_session, hub):
    hub.repos.private= False
    await associate(client, URL)
    await stride_linddun_completed(same_session)
    user= await same_session.scalar(select(User))

    async with analysis_stages.tracked(analysis_stages.bound(same_session), user, "o", "r", "dfd"):
        pass

    assert (await listed(client))[0]["analysis"]["stages"]["stride_linddun"]== "pending"


async def test_a_dfd_from_the_cache_keeps_stride_linddun(client, same_session, hub):
    hub.repos.private= False
    await associate(client, URL)
    await stride_linddun_completed(same_session)
    user= await same_session.scalar(select(User))

    await analysis_stages.mark_completed(analysis_stages.bound(same_session), user, "o", "r", "dfd")

    assert (await listed(client))[0]["analysis"]["stages"]["stride_linddun"]== "completed"


async def test_another_stage_keeps_stride_linddun(client, same_session, hub):
    hub.repos.private= False
    await associate(client, URL)
    await stride_linddun_completed(same_session)
    user= await same_session.scalar(select(User))

    async with analysis_stages.tracked(analysis_stages.bound(same_session), user, "o", "r", "git"):
        pass

    assert (await listed(client))[0]["analysis"]["stages"]["stride_linddun"]== "completed"
