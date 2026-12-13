"""PUT /repositories/analysis/stride_linddun: o frontend avisa quando o STRIDE e o LINDDUN acabam (correm no navegador)."""
import pytest
from sqlalchemy import select

from app.models import AnalysisStage, User
from app.services import analysis_stages

from test_analysis_stages import listed, same_session
from test_auth import client, keycloak
from test_github_oauth import github_app, hub
from test_repositories import associate, headers

pytestmark= pytest.mark.anyio

URL= "https://github.com/o/r"


async def report(client, status="completed", repository="o/r", **token_args):
    return await client.put("/repositories/analysis/stride_linddun", json={"repository": repository, "status": status}, headers=headers(**token_args))


async def dfd_done(session):
    user= await session.scalar(select(User))
    async with analysis_stages.tracked(analysis_stages.bound(session), user, "o", "r", "dfd"):
        pass


async def stride_linddun_row(session):
    return await session.scalar(select(AnalysisStage).where(AnalysisStage.stage== "stride_linddun"))


async def test_without_an_account_is_refused(client):
    response= await client.put("/repositories/analysis/stride_linddun", json={"repository": "o/r", "status": "completed"})

    assert response.status_code== 401


async def test_a_repository_that_is_not_associated_is_not_found(client, same_session, hub):
    response= await report(client)

    assert response.status_code== 404
    assert response.json()["detail"]== "Repositório não encontrado"


async def test_another_persons_repository_is_not_found(client, same_session, hub):
    hub.repos.private= False
    await associate(client, URL)
    await dfd_done(same_session)

    response= await report(client, sub="sub-2", email="rui@example.com", preferred_username="rui")

    assert response.status_code== 404
    assert await stride_linddun_row(same_session) is None


async def test_an_invalid_repository_is_refused(client, same_session, hub):
    response= await report(client, repository="not a repository")

    assert response.status_code== 400


@pytest.mark.parametrize("status", ["running", "pending", "needs_app", ""])
async def test_only_completed_or_failed_are_accepted(client, same_session, hub, status):
    response= await report(client, status=status)

    assert response.status_code== 422


async def test_without_a_dfd_the_stage_stays_pending(client, same_session, hub):
    hub.repos.private= False
    await associate(client, URL)

    response= await report(client)

    assert response.status_code== 200
    assert response.json()["stages"]["stride_linddun"]== "pending"
    assert await stride_linddun_row(same_session) is None


async def test_a_failed_dfd_keeps_the_stage_pending(client, same_session, hub):
    hub.repos.private= False
    await associate(client, URL)
    user= await same_session.scalar(select(User))
    with pytest.raises(RuntimeError):
        async with analysis_stages.tracked(analysis_stages.bound(same_session), user, "o", "r", "dfd"):
            raise RuntimeError("boom")

    response= await report(client)

    assert response.json()["stages"]["stride_linddun"]== "pending"


async def test_after_the_dfd_the_stage_is_completed(client, same_session, hub):
    hub.repos.private= False
    await associate(client, URL)
    await dfd_done(same_session)

    response= await report(client)

    assert response.status_code== 200
    assert response.json()["stages"]== {"git": "running", "dfd": "completed", "stride_linddun": "completed"}
    assert (await listed(client))[0]["analysis"]== response.json()
    assert (await stride_linddun_row(same_session)).completed_at is not None


@pytest.mark.parametrize("repository", ["O/R", "https://github.com/O/R", "https://github.com/o/r.git"])
async def test_the_repository_can_be_written_in_any_form(client, same_session, hub, repository):
    hub.repos.private= False
    await associate(client, URL)
    await dfd_done(same_session)

    response= await report(client, repository=repository)

    assert response.json()["stages"]["stride_linddun"]== "completed"


async def test_a_failure_is_recorded_without_a_date_and_can_be_retried(client, same_session, hub):
    hub.repos.private= False
    await associate(client, URL)
    await dfd_done(same_session)

    failed= await report(client, status="failed")
    assert failed.json()["stages"]["stride_linddun"]== "failed"
    assert (await stride_linddun_row(same_session)).completed_at is None

    retried= await report(client)
    assert retried.json()["stages"]["stride_linddun"]== "completed"


async def test_reporting_again_on_the_same_dfd_changes_nothing(client, same_session, hub):
    hub.repos.private= False
    await associate(client, URL)
    await dfd_done(same_session)
    first= (await report(client)).json()
    completed_at= (await stride_linddun_row(same_session)).completed_at

    again= await report(client)
    failed= await report(client, status="failed")

    assert again.json()== first
    assert failed.json()["stages"]["stride_linddun"]== "completed"
    same_session.expire_all()
    assert (await stride_linddun_row(same_session)).completed_at== completed_at


async def test_a_new_dfd_asks_for_a_new_report(client, same_session, hub):
    hub.repos.private= False
    await associate(client, URL)
    await dfd_done(same_session)
    await report(client)

    await dfd_done(same_session)
    assert (await listed(client))[0]["analysis"]["stages"]["stride_linddun"]== "pending"

    response= await report(client)
    assert response.json()["stages"]["stride_linddun"]== "completed"
