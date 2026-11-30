import os
import uuid

import httpx
import pytest
from fastapi import HTTPException
from pymongo.errors import ServerSelectionTimeoutError

from app.models import Repository, User
from app.routers import history as history_router
from app.routers.history import get_history_service, owned_repository
from app.services import audit
from app.services.auth import get_current_user
from app.services.guard import RateLimiter
from app.services.history.crypto import Keyring
from app.services.history.service import HistoryService
from app.services.history.store import InMemorySnapshotStore
from main import app

from test_history_service import activity, graph

pytestmark= pytest.mark.anyio

ANA= User(id=uuid.uuid4(), keycloak_sub="sub-ana", email="ana@example.com")
BIA= User(id=uuid.uuid4(), keycloak_sub="sub-bia", email="bia@example.com")
ANA_REPO= Repository(id=uuid.uuid4(), user_id=ANA.id, url="https://github.com/octo/app", provider="github", name="octo/app", is_private=True)
BIA_REPO= Repository(id=uuid.uuid4(), user_id=BIA.id, url="https://github.com/octo/other", provider="github", name="octo/other", is_private=False)


class SpyKeyring(Keyring):
    opened= 0

    def open(self, sealed, aad):
        SpyKeyring.opened+= 1
        return super().open(sealed, aad)


class World:
    def __init__(self, monkeypatch):
        self.store= InMemorySnapshotStore()
        self.service= self.build()
        self.current= ANA
        self.calls: list[str]= []
        self.audited: list[tuple]= []
        self.fail_with: Exception | None= None
        self.dfd, self.git= graph(), activity()
        SpyKeyring.opened= 0

        async def produce_dfd(request, user, session, repository):
            self.calls.append("dfd")
            if self.fail_with:
                raise self.fail_with
            return self.dfd

        async def produce_git(request, user, session, repository):
            self.calls.append("git")
            if self.fail_with:
                raise self.fail_with
            return self.git

        monkeypatch.setattr(history_router, "produce_dfd", produce_dfd)
        monkeypatch.setattr(history_router, "produce_git", produce_git)
        monkeypatch.setitem(history_router.PRODUCERS, "dfd", produce_dfd)
        monkeypatch.setitem(history_router.PRODUCERS, "git", produce_git)
        monkeypatch.setattr(audit, "record", lambda session, action, **kwargs: self.audited.append((action, kwargs)))

    def build(self, **limits) -> HistoryService:
        return HistoryService(self.store, SpyKeyring({"k1": os.urandom(32)}, "k1"), retention_days=365,
                              max_per_repo=limits.get("max_per_repo", 50), max_payload_bytes=limits.get("max_payload_bytes", 1_000_000))


@pytest.fixture
async def world(no_database, monkeypatch):
    state= World(monkeypatch)
    repositories= {ANA_REPO.id: ANA_REPO, BIA_REPO.id: BIA_REPO}

    async def fake_owned(repository_id: uuid.UUID, user: User= history_router.Depends(get_current_user)):
        repository= repositories.get(repository_id)
        if repository is None or repository.user_id != user.id:
            raise HTTPException(404, "Repositório não encontrado")
        return repository

    app.dependency_overrides[get_current_user]= lambda: state.current
    app.dependency_overrides[owned_repository]= fake_owned
    app.dependency_overrides[get_history_service]= lambda: state.service
    app.state.history_limiter= RateLimiter(100, 60)
    yield state
    for dependency in (get_current_user, owned_repository, get_history_service):
        app.dependency_overrides.pop(dependency, None)
    app.state.history_limiter= None


@pytest.fixture
async def http():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client


def base(repository=ANA_REPO) -> str:
    return f"/repositories/{repository.id}/history/snapshots"


async def save(http, kinds=("dfd", "git"), repository=ANA_REPO):
    return await http.post(base(repository), json={"kinds": list(kinds)})


# --- quem pode ----------------------------------------------------------------------------------------------------------


async def test_every_endpoint_needs_a_signed_in_user(no_database, http):
    snapshot= uuid.uuid4()
    for method, path in [("POST", base()), ("GET", base()), ("GET", f"{base()}/{snapshot}"), ("DELETE", f"{base()}/{snapshot}")]:
        response= await http.request(method, path, json={"kinds": ["dfd"]} if method== "POST" else None)
        assert response.status_code== 401, (method, path)


async def test_someone_elses_repository_looks_like_it_does_not_exist(world, http):
    created= (await save(http)).json()
    world.current= BIA
    world.calls.clear()

    for method, path in [("POST", base(ANA_REPO)), ("GET", base(ANA_REPO)), ("GET", f"{base(ANA_REPO)}/{created[0]['id']}"),
                         ("DELETE", f"{base(ANA_REPO)}/{created[0]['id']}")]:
        response= await http.request(method, path, json={"kinds": ["dfd"]} if method== "POST" else None)
        assert response.status_code== 404, (method, path)
    assert world.calls== []


async def test_a_snapshot_id_from_one_repository_does_not_work_under_another(world, http):
    created= (await save(http)).json()
    world.current= BIA

    assert (await http.get(f"{base(BIA_REPO)}/{created[0]['id']}")).status_code== 404
    assert (await http.delete(f"{base(BIA_REPO)}/{created[0]['id']}")).status_code== 404
    world.current= ANA
    assert (await http.get(f"{base(ANA_REPO)}/{created[0]['id']}")).status_code== 200


async def test_a_repository_that_does_not_exist_is_a_404_and_a_bad_id_is_a_422(world, http):
    assert (await http.get(f"/repositories/{uuid.uuid4()}/history/snapshots")).status_code== 404
    assert (await http.get("/repositories/not-a-uuid/history/snapshots")).status_code== 422
    assert (await http.get(f"{base()}/not-a-uuid")).status_code== 422


# --- criar ---------------------------------------------------------------------------------------------------------------


async def test_saving_runs_the_analyses_on_the_server_and_returns_summaries_only(world, http):
    response= await save(http)

    assert response.status_code== 201
    body= response.json()
    assert {item["kind"] for item in body}== {"dfd", "git"} and world.calls== ["dfd", "git"]
    dfd= next(item for item in body if item["kind"]== "dfd")
    assert dfd["summary"]["nodes"]== 4 and dfd["id"] and dfd["created_at"] and dfd["expires_at"]
    assert all("payload" not in item and "crypto" not in item for item in body)
    assert "Postgres" not in response.text


async def test_the_body_cannot_carry_content_to_store(world, http):
    response= await http.post(base(), json={"kinds": ["dfd"], "payload": {"evil": True}, "summary": {"nodes": 999}})

    assert response.status_code== 201
    stored= (await http.get(base())).json()[0]
    assert stored["summary"]["nodes"]== 4
    assert "evil" not in str((await http.get(f"{base()}/{stored['id']}")).json())


@pytest.mark.parametrize("body", [{}, {"kinds": []}, {"kinds": ["stride"]}, {"kinds": ["dfd", "dfd"]}, {"kinds": "dfd"}, {"kinds": [{"$ne": 1}]}])
async def test_the_requested_kinds_are_validated(world, http, body):
    response= await http.post(base(), json=body)

    assert response.status_code== 422
    assert world.calls== []


async def test_when_an_analysis_fails_nothing_is_stored(world, http):
    world.fail_with= HTTPException(502, "Falha ao contactar o GitHub")

    response= await save(http)

    assert response.status_code== 502
    assert await world.store.count(str(ANA.id), str(ANA_REPO.id))== 0


async def test_the_limit_per_repository_is_a_conflict_and_does_no_work(world, http):
    world.service= world.build(max_per_repo=1)

    first= await save(http, ["dfd"])
    second= await save(http, ["git"])

    assert first.status_code== 201 and second.status_code== 409
    assert world.calls== ["dfd"]


async def test_too_many_saves_in_a_short_time_are_rate_limited(world, http):
    app.state.history_limiter= RateLimiter(2, 60)

    statuses= [(await save(http, ["dfd"])).status_code for _ in range(3)]

    assert statuses== [201, 201, 429]
    assert world.calls== ["dfd", "dfd"]
    assert int((await save(http, ["dfd"])).headers["Retry-After"]) >= 1


async def test_the_rate_limit_is_per_user(world, http):
    app.state.history_limiter= RateLimiter(1, 60)

    assert (await save(http, ["dfd"])).status_code== 201
    assert (await save(http, ["dfd"])).status_code== 429
    world.current= BIA
    assert (await save(http, ["dfd"], BIA_REPO)).status_code== 201


async def test_an_oversized_analysis_is_refused_and_nothing_is_stored(world, http):
    world.service= world.build(max_payload_bytes=3000)
    world.dfd= graph(nodes=graph()["nodes"] * 200)

    response= await save(http, ["git", "dfd"])

    assert response.status_code== 413
    assert await world.store.count(str(ANA.id), str(ANA_REPO.id))== 0


# --- ler -----------------------------------------------------------------------------------------------------------------


async def test_the_list_shows_summaries_newest_first_and_never_decrypts(world, http):
    await save(http, ["dfd"])
    await save(http, ["git"])
    SpyKeyring.opened= 0

    response= await http.get(base())

    assert response.status_code== 200
    assert [item["kind"] for item in response.json()]== ["git", "dfd"]
    assert all("payload" not in item for item in response.json())
    assert SpyKeyring.opened== 0
    assert response.headers["Cache-Control"]== "no-store"


async def test_the_list_can_be_filtered_by_kind(world, http):
    await save(http)

    assert [item["kind"] for item in (await http.get(base(), params={"kind": "git"})).json()]== ["git"]
    assert (await http.get(base(), params={"kind": "stride"})).status_code== 422


async def test_opening_a_snapshot_returns_the_decrypted_payload(world, http):
    created= (await save(http, ["dfd"])).json()[0]

    response= await http.get(f"{base()}/{created['id']}")

    assert response.status_code== 200
    body= response.json()
    assert body["id"]== created["id"] and body["payload"]["nodes"][2]["name"]== "Postgres"
    assert response.headers["Cache-Control"]== "no-store"


async def test_opening_an_unknown_snapshot_is_a_404(world, http):
    assert (await http.get(f"{base()}/{uuid.uuid4()}")).status_code== 404


async def test_a_record_that_cannot_be_decrypted_is_a_generic_500(world, http):
    created= (await save(http, ["dfd"])).json()[0]
    world.store._records[created["id"]].crypto["ciphertext"]= b"\x00" * 40

    response= await http.get(f"{base()}/{created['id']}")

    assert response.status_code== 500
    assert response.json()== {"detail": "O registo não pôde ser lido"}


# --- apagar --------------------------------------------------------------------------------------------------------------


async def test_deleting_removes_the_snapshot(world, http):
    created= (await save(http, ["dfd"])).json()[0]

    assert (await http.delete(f"{base()}/{created['id']}")).status_code== 204
    assert (await http.get(f"{base()}/{created['id']}")).status_code== 404
    assert (await http.delete(f"{base()}/{created['id']}")).status_code== 404


# --- auditoria e indisponibilidade ---------------------------------------------------------------------------------------


async def test_creating_reading_and_deleting_are_audited_without_any_content(world, http):
    created= (await save(http, ["dfd"])).json()[0]
    await http.get(f"{base()}/{created['id']}")
    await http.delete(f"{base()}/{created['id']}")

    actions= [action for action, _ in world.audited]
    assert actions== ["history.created", "history.read", "history.deleted"]
    assert all(kwargs["user_id"]== ANA.id for _, kwargs in world.audited)
    assert all("Postgres" not in str(kwargs) and "nodes" not in str(kwargs) for _, kwargs in world.audited)
    assert world.audited[1][1]["details"]== {"repository_id": str(ANA_REPO.id), "snapshot_id": created["id"]}


async def test_without_the_history_configuration_the_endpoints_fail_closed(no_database, http):
    app.dependency_overrides[get_current_user]= lambda: ANA
    app.dependency_overrides[owned_repository]= lambda: ANA_REPO
    try:
        response= await http.get(base())
    finally:
        app.dependency_overrides.pop(get_current_user, None)
        app.dependency_overrides.pop(owned_repository, None)

    assert response.status_code== 503


async def test_a_database_failure_is_a_503_that_does_not_leak_the_connection_details(world, http):
    async def broken(*args, **kwargs):
        raise ServerSelectionTimeoutError("mongodb://admin:hunter2@db.internal:27017 timed out")

    world.store.list= broken

    response= await http.get(base())

    assert response.status_code== 503
    assert "hunter2" not in response.text and "db.internal" not in response.text
