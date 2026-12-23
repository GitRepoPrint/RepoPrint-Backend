import uuid
from datetime import datetime, timezone

import httpx
import pytest
from fastapi import HTTPException
from pymongo.errors import ServerSelectionTimeoutError

from app.db.session import get_session
from app.models import User
from app.routers import history as history_router
from app.routers import me as me_router
from app.routers import repositories as repositories_router
from app.routers.history import optional_history_store
from app.services import account, github_oauth, keycloak_admin
from app.services.auth import current_claims, get_current_user
from app.services.history.store import SnapshotRecord
from main import app
from memory_store import InMemorySnapshotStore

pytestmark= pytest.mark.anyio

NOW= datetime(2026, 11, 30, tzinfo=timezone.utc)
ANA= User(id=uuid.uuid4(), keycloak_sub="sub-ana", email="ana@example.com")
BIA= User(id=uuid.uuid4(), keycloak_sub="sub-bia", email="bia@example.com")


def record(user, repository="repo-1", **extra):
    values= dict(id=str(uuid.uuid4()), user_id=str(user.id), repository_id=repository, kind="dfd", schema_version=1, created_at=NOW,
                 expires_at=NOW, commit_sha=None, branch=None, summary={"nodes": 3},
                 crypto={"key_id": "k1", "wrapped_key": b"w", "wrap_nonce": b"n", "nonce": b"m", "ciphertext": b"SECRET-CIPHERTEXT"}, payload_bytes=1)
    return SnapshotRecord(**{**values, **extra})


class Result:
    def __init__(self, rowcount=1):
        self.rowcount= rowcount

    def first(self):
        return object() if self.rowcount else None


class StubSession:
    """Uma sessão sem base de dados: devolve sempre "nada" e regista o que lhe fazem."""

    def __init__(self, user_id=None, rowcount=1):
        self.user_id, self.rowcount= user_id, rowcount
        self.executed, self.commits, self.rollbacks= 0, 0, 0

    async def scalars(self, *args, **kwargs):
        return []

    async def scalar(self, *args, **kwargs):
        return self.user_id

    async def execute(self, *args, **kwargs):
        self.executed+= 1
        return Result(self.rowcount)

    def add(self, *args):
        pass

    async def commit(self):
        self.commits+= 1

    async def rollback(self):
        self.rollbacks+= 1


class BrokenStore(InMemorySnapshotStore):
    async def _down(self, *args):
        raise ServerSelectionTimeoutError("mongodb://admin:hunter2@db.internal timed out")

    delete_for_user= delete_for_repository= export_for_user= _down


@pytest.fixture(autouse=True)
def quiet_outside_world(monkeypatch):
    async def nothing(*args, **kwargs):
        return None

    monkeypatch.setattr(github_oauth, "revoke_stored", nothing)
    monkeypatch.setattr(keycloak_admin, "delete_user", nothing)


# --- exportar ------------------------------------------------------------------------------------------------------------


async def test_the_export_has_the_users_snapshot_summaries_and_not_the_encrypted_content():
    store= InMemorySnapshotStore()
    await store.insert(record(ANA, summary={"nodes": 7}))
    await store.insert(record(BIA))

    data= await account.export_user_data(StubSession(), ANA, store)

    assert [item["summary"] for item in data["history_snapshots"]]== [{"nodes": 7}]
    assert "SECRET-CIPHERTEXT" not in str(data) and "crypto" not in data["history_snapshots"][0]


async def test_the_export_still_works_when_the_history_is_not_configured():
    data= await account.export_user_data(StubSession(), ANA)

    assert data["history_snapshots"]== []


# --- apagar a conta ------------------------------------------------------------------------------------------------------


async def test_deleting_the_account_deletes_the_users_snapshots_and_nobody_elses():
    store= InMemorySnapshotStore()
    await store.insert(record(ANA))
    await store.insert(record(ANA, repository="repo-2"))
    theirs= record(BIA)
    await store.insert(theirs)
    session= StubSession(user_id=ANA.id)

    await account.delete_account(session, "sub-ana", store)

    assert await store.count(str(ANA.id), "repo-1")== 0 and await store.count(str(ANA.id), "repo-2")== 0
    assert await store.get(str(BIA.id), "repo-1", theirs.id) is not None
    assert session.commits== 1


async def test_if_the_history_cannot_be_deleted_nothing_else_is_deleted():
    session= StubSession(user_id=ANA.id)

    with pytest.raises(ServerSelectionTimeoutError):
        await account.delete_account(session, "sub-ana", BrokenStore())

    assert session.executed== 0 and session.commits== 0


async def test_deleting_an_account_without_history_works_as_before():
    session= StubSession(user_id=ANA.id)

    await account.delete_account(session, "sub-ana")

    assert session.executed== 1 and session.commits== 1


async def test_deleting_an_account_that_does_not_exist_touches_no_history():
    store= InMemorySnapshotStore()
    await store.insert(record(BIA))

    await account.delete_account(StubSession(user_id=None), "sub-nobody", store)

    assert await store.count(str(BIA.id), "repo-1")== 1


# --- remover um repositório ----------------------------------------------------------------------------------------------


async def test_removing_a_repository_deletes_its_snapshots_only():
    store= InMemorySnapshotStore()
    await store.insert(record(ANA))
    kept= record(ANA, repository="repo-2")
    await store.insert(kept)
    repository_id= uuid.uuid4()
    await store.insert(record(ANA, repository=str(repository_id)))
    session= StubSession()

    await repositories_router.remove(repository_id, ANA, session, store)

    assert await store.count(str(ANA.id), str(repository_id))== 0
    assert await store.count(str(ANA.id), "repo-1")== 1 and await store.get(str(ANA.id), "repo-2", kept.id) is not None
    assert session.commits== 1


async def test_removing_a_repository_that_is_not_yours_is_a_404_and_touches_no_history():
    store= InMemorySnapshotStore()
    repository_id= uuid.uuid4()
    await store.insert(record(BIA, repository=str(repository_id)))

    with pytest.raises(HTTPException) as error:
        await repositories_router.remove(repository_id, ANA, StubSession(rowcount=0), store)

    assert error.value.status_code== 404
    assert await store.count(str(BIA.id), str(repository_id))== 1


async def test_if_the_history_cannot_be_deleted_the_repository_stays():
    session= StubSession()

    with pytest.raises(HTTPException) as error:
        await repositories_router.remove(uuid.uuid4(), ANA, session, BrokenStore())

    assert error.value.status_code== 503
    assert session.rollbacks== 1 and session.commits== 0
    assert "hunter2" not in str(error.value.detail)


async def test_removing_a_repository_without_history_works_as_before():
    session= StubSession()

    await repositories_router.remove(uuid.uuid4(), ANA, session, None)

    assert session.commits== 1


# --- a ligação aos endpoints ---------------------------------------------------------------------------------------------


async def test_the_export_and_delete_endpoints_hand_the_history_store_over(no_database, monkeypatch):
    store= InMemorySnapshotStore()
    seen= {}

    async def fake_export(session, user, history_store=None):
        seen["export"]= history_store
        return {}

    async def fake_delete(session, sub, history_store=None):
        seen["delete"]= history_store

    monkeypatch.setattr(account, "export_user_data", fake_export)
    monkeypatch.setattr(account, "delete_account", fake_delete)
    app.dependency_overrides[get_current_user]= lambda: ANA
    app.dependency_overrides[current_claims]= lambda: {"sub": "sub-ana"}
    app.dependency_overrides[optional_history_store]= lambda: store
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
            assert (await http.get("/me/export")).status_code== 200
            assert (await http.delete("/me")).status_code== 204
    finally:
        for dependency in (get_current_user, current_claims, optional_history_store):
            app.dependency_overrides.pop(dependency, None)

    assert seen== {"export": store, "delete": store}


async def test_the_history_store_is_only_used_when_mongo_is_configured(monkeypatch):
    from pydantic import SecretStr

    monkeypatch.setattr(history_router.settings, "mongo_url", None)
    assert await optional_history_store() is None

    monkeypatch.setattr(history_router.settings, "mongo_url", SecretStr("mongodb://localhost:27017"))
    try:
        assert await optional_history_store() is not None
    finally:
        history_router._mongo.cache_clear()


async def test_a_history_failure_during_export_or_account_deletion_is_a_503_without_details():
    async def stub_session():
        yield StubSession(user_id=ANA.id)

    app.dependency_overrides[get_session]= stub_session
    app.dependency_overrides[get_current_user]= lambda: ANA
    app.dependency_overrides[current_claims]= lambda: {"sub": "sub-ana"}
    app.dependency_overrides[optional_history_store]= lambda: BrokenStore()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
            export, deletion= await http.get("/me/export"), await http.delete("/me")
    finally:
        for dependency in (get_session, get_current_user, current_claims, optional_history_store):
            app.dependency_overrides.pop(dependency, None)

    assert export.status_code== 503 and deletion.status_code== 503
    assert "hunter2" not in export.text + deletion.text and "db.internal" not in export.text + deletion.text
