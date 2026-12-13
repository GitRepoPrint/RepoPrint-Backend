import pytest
from sqlalchemy import select

from app.config import settings
from app.models import User
from app.routers import dfd as dfd_router
from app.services import analysis_stages, background_analysis
from app.services import github_app as app_service
from app.services.github_app import GitHubAppError
from app.services.guard import DfdGuard

from conftest import real_run_initial
from test_auth import client, keycloak
from test_github_oauth import github_app, hub
from test_repositories import associate, headers

pytestmark= pytest.mark.anyio

URL= "https://github.com/o/r"


@pytest.fixture
def recorded(monkeypatch):
    calls= []

    async def record(*args, **kwargs):
        calls.append(args)

    monkeypatch.setattr(background_analysis, "run_initial", record)
    return calls


@pytest.fixture
def analysed(monkeypatch):
    calls= []

    async def fake(owner, repo, group_by, progress=None, token=None):
        calls.append((owner, repo, group_by, token))
        return {"nodes": []}

    monkeypatch.setattr(dfd_router, "_analyse_repository", fake)
    return calls


async def run(session, *, private):
    user= await session.scalar(select(User))
    guard= DfdGuard.from_settings(settings)
    await real_run_initial(guard, user, "o", "r", private, analysis_stages.bound(session))
    return guard


async def stages_of(client):
    return (await client.get("/repositories", headers=headers())).json()[0]["analysis"]["stages"]


async def test_adding_a_repository_schedules_the_background_analysis(client, hub, recorded):
    hub.repos.private= False

    await associate(client, URL)

    assert len(recorded)== 1
    _, user, owner, repo, private= recorded[0]
    assert (owner, repo, private)== ("o", "r", False)


async def test_a_public_repository_gets_both_stages_completed_and_the_dfd_cached(client, session, hub, analysed):
    hub.repos.private= False
    await associate(client, URL)

    guard= await run(session, private=False)

    assert (await stages_of(client))== {"git": "completed", "dfd": "completed", "stride_linddun": "pending"}
    assert analysed== [("o", "r", "directory", None)]
    assert guard.cache.get(("o", "r", "directory"))== {"nodes": []}


async def test_a_private_repository_without_the_app_stops_at_the_dfd(client, session, hub, analysed, monkeypatch):
    hub.repos.private= False
    await associate(client, URL)

    async def not_installed(*args):
        raise GitHubAppError(404, "Instala a app", app_service.NOT_INSTALLED)

    monkeypatch.setattr(app_service, "private_token", not_installed)

    await run(session, private=True)

    assert (await stages_of(client))== {"git": "completed", "dfd": "needs_app", "stride_linddun": "pending"}
    assert analysed== []


async def test_a_private_repository_with_no_app_configured_also_needs_the_app(client, session, hub, analysed, monkeypatch):
    hub.repos.private= False
    await associate(client, URL)

    async def none(*args):
        return None

    monkeypatch.setattr(app_service, "private_token", none)

    await run(session, private=True)

    assert (await stages_of(client))["dfd"]== "needs_app"


async def test_a_private_repository_with_the_app_is_read_with_the_installation_token(client, session, hub, analysed, monkeypatch):
    hub.repos.private= False
    await associate(client, URL)

    async def token(*args):
        return "ghs_install"

    monkeypatch.setattr(app_service, "private_token", token)

    guard= await run(session, private=True)

    user= await session.scalar(select(User))
    assert (await stages_of(client))["dfd"]== "completed"
    assert analysed== [("o", "r", "directory", "ghs_install")]
    assert guard.cache.get(("private", str(user.id), "o", "r", "directory"))== {"nodes": []}
    assert guard.cache.get(("o", "r", "directory")) is None


async def test_a_crash_in_the_dfd_marks_it_failed_and_leaves_the_git_stage_alone(client, session, hub, monkeypatch):
    hub.repos.private= False
    await associate(client, URL)

    async def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(dfd_router, "_analyse_repository", boom)

    await run(session, private=False)

    assert (await stages_of(client))== {"git": "completed", "dfd": "failed", "stride_linddun": "pending"}


async def test_without_a_free_slot_the_dfd_goes_back_to_pending(client, session, hub, analysed, monkeypatch):
    hub.repos.private= False
    await associate(client, URL)

    async def no_slot(self):
        return None

    monkeypatch.setattr(DfdGuard, "lease", no_slot)

    await run(session, private=False)

    assert (await stages_of(client))["dfd"]== "pending"
    assert analysed== []
