import uuid
from datetime import datetime, timedelta, timezone

import pytest
from pymongo import AsyncMongoClient

from app.config import settings
from app.services.history.store import WRAPPING, MongoSnapshotStore, SnapshotRecord
from memory_store import InMemorySnapshotStore

pytestmark= pytest.mark.anyio

SEALED= {"key_id": "k1", "wrapped_key": b"w", "wrap_nonce": b"n" * 12, "nonce": b"m" * 12, "ciphertext": b"c"}
NOW= datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)


def record(user="user-1", repository="repo-1", kind="dfd", minutes=0, **extra) -> SnapshotRecord:
    created= NOW + timedelta(minutes=minutes)
    values= {
        "id": str(uuid.uuid4()), "user_id": user, "repository_id": repository, "kind": kind, "schema_version": 1,
        "created_at": created, "expires_at": created + timedelta(days=365), "commit_sha": "abc123", "branch": "main",
        "summary": {"nodes": 3}, "crypto": dict(SEALED), "payload_bytes": 10,
    }
    return SnapshotRecord(**{**values, **extra})


@pytest.fixture(params=["memory", "mongo"])
async def store(request):
    if request.param== "memory":
        yield InMemorySnapshotStore()
        return
    if not (settings.mongo_url and settings.mongo_db.endswith("_test")):
        pytest.skip("Os testes do MongoDB apagam a coleção: define MONGO_URL e MONGO_DB com um nome terminado em _test.")
    client= AsyncMongoClient(settings.mongo_url.get_secret_value(), serverSelectionTimeoutMS=1500)
    collection= client[settings.mongo_db]["analysis_snapshots_test"]
    try:
        await collection.delete_many({})
    except Exception:
        await client.close()
        pytest.skip("MongoDB indisponível.")
    mongo= MongoSnapshotStore(collection)
    await mongo.ensure_indexes()
    yield mongo
    await collection.delete_many({})
    await client.close()


async def test_a_stored_record_is_found_by_its_owner(store):
    saved= record()
    await store.insert(saved)

    found= await store.get("user-1", "repo-1", saved.id)

    assert found.id== saved.id and found.kind== "dfd" and found.summary== {"nodes": 3} and found.commit_sha== "abc123"
    assert found.crypto== SEALED


async def test_a_record_is_invisible_to_other_users_and_other_repositories(store):
    saved= record()
    await store.insert(saved)

    assert await store.get("user-2", "repo-1", saved.id) is None
    assert await store.get("user-1", "repo-2", saved.id) is None
    assert await store.get("user-1", "repo-1", str(uuid.uuid4())) is None


async def test_listing_returns_the_newest_first_and_never_the_encrypted_payload(store):
    old, new= record(minutes=0), record(minutes=5)
    await store.insert(old)
    await store.insert(new)

    listed= await store.list("user-1", "repo-1")

    assert [item.id for item in listed]== [new.id, old.id]
    assert all(item.crypto is None for item in listed)


async def test_listing_can_be_filtered_by_kind(store):
    await store.insert(record(kind="dfd"))
    await store.insert(record(kind="git"))

    assert [item.kind for item in await store.list("user-1", "repo-1", kind="git")]== ["git"]


async def test_listing_only_shows_the_owners_records_for_that_repository(store):
    mine= record()
    await store.insert(mine)
    await store.insert(record(user="user-2"))
    await store.insert(record(repository="repo-2"))

    assert [item.id for item in await store.list("user-1", "repo-1")]== [mine.id]


async def test_counting_is_per_user_and_repository(store):
    await store.insert(record())
    await store.insert(record())
    await store.insert(record(user="user-2"))

    assert await store.count("user-1", "repo-1")== 2
    assert await store.count("user-2", "repo-1")== 1
    assert await store.count("user-1", "repo-2")== 0


async def test_only_the_owner_can_delete_a_record(store):
    saved= record()
    await store.insert(saved)

    assert await store.delete("user-2", "repo-1", saved.id) is False
    assert await store.delete("user-1", "repo-2", saved.id) is False
    assert await store.get("user-1", "repo-1", saved.id) is not None
    assert await store.delete("user-1", "repo-1", saved.id) is True
    assert await store.get("user-1", "repo-1", saved.id) is None
    assert await store.delete("user-1", "repo-1", saved.id) is False


async def test_removing_a_repository_removes_only_its_records(store):
    await store.insert(record())
    await store.insert(record())
    other= record(repository="repo-2")
    await store.insert(other)

    assert await store.delete_for_repository("user-1", "repo-1")== 2
    assert await store.count("user-1", "repo-1")== 0
    assert await store.get("user-1", "repo-2", other.id) is not None


async def test_removing_a_user_removes_all_their_records_and_nobody_elses(store):
    await store.insert(record())
    await store.insert(record(repository="repo-2"))
    theirs= record(user="user-2")
    await store.insert(theirs)

    assert await store.delete_for_user("user-1")== 2
    assert await store.get("user-2", "repo-1", theirs.id) is not None


async def test_the_export_has_metadata_and_summary_but_not_the_encrypted_payload(store):
    await store.insert(record(summary={"nodes": 7}))
    await store.insert(record(user="user-2"))

    exported= await store.export_for_user("user-1")

    assert len(exported)== 1
    assert exported[0]["summary"]== {"nodes": 7} and exported[0]["kind"]== "dfd" and exported[0]["repository_id"]== "repo-1"
    assert "crypto" not in exported[0] and "ciphertext" not in str(exported[0])


@pytest.mark.parametrize("hostile", [{"$ne": None}, {"$gt": ""}, ["user-1"], None, 5])
async def test_query_operators_cannot_be_smuggled_in_as_identifiers(store, hostile):
    saved= record()
    await store.insert(saved)

    with pytest.raises(TypeError):
        await store.get(hostile, "repo-1", saved.id)
    with pytest.raises(TypeError):
        await store.list("user-1", hostile)
    with pytest.raises(TypeError):
        await store.delete("user-1", "repo-1", hostile)
    with pytest.raises(TypeError):
        await store.delete_for_user(hostile)
    if hostile is not None:  # sem tipo (None) é só "sem filtro"
        with pytest.raises(TypeError):
            await store.list("user-1", "repo-1", kind=hostile)


async def test_mongo_expiry_is_configured_on_the_expires_at_field():
    if not (settings.mongo_url and settings.mongo_db.endswith("_test")):
        pytest.skip("Os testes do MongoDB apagam a coleção: define MONGO_URL e MONGO_DB com um nome terminado em _test.")
    client= AsyncMongoClient(settings.mongo_url.get_secret_value(), serverSelectionTimeoutMS=1500)
    collection= client[settings.mongo_db]["analysis_snapshots_test"]
    try:
        await collection.delete_many({})
        await MongoSnapshotStore(collection).ensure_indexes()
        indexes= await collection.index_information()
    except Exception:
        pytest.skip("MongoDB indisponível.")
    finally:
        await client.close()

    assert any(index.get("expireAfterSeconds")== 0 and index["key"]== [("expires_at", 1)] for index in indexes.values())
    assert any(index["key"]== [("user_id", 1), ("repository_id", 1), ("created_at", -1)] for index in indexes.values())


async def test_maintenance_can_walk_and_replace_the_crypto_of_every_users_records(store):
    first, second= record(user="user-1"), record(user="user-2")
    await store.insert(first)
    await store.insert(second)

    seen= {item.id: item async for item in store.maintenance_iter_crypto()}

    wrapping= {field: SEALED[field] for field in WRAPPING}
    assert set(seen)== {first.id, second.id} and seen[first.id].user_id== "user-1"
    assert {field: seen[first.id].crypto[field] for field in WRAPPING}== wrapping
    replacement= {**SEALED, "key_id": "k2", "wrapped_key": b"new"}
    assert await store.maintenance_update_crypto(first.id, SEALED, replacement) is True
    assert (await store.get("user-1", "repo-1", first.id)).crypto== replacement
    assert (await store.get("user-2", "repo-1", second.id)).crypto== SEALED


async def test_maintenance_does_not_replace_a_record_that_changed_in_the_meantime(store):
    saved= record()
    await store.insert(saved)

    assert await store.maintenance_update_crypto(saved.id, {**SEALED, "wrapped_key": b"stale"}, {**SEALED, "key_id": "k2"}) is False
    assert (await store.get("user-1", "repo-1", saved.id)).crypto== SEALED
