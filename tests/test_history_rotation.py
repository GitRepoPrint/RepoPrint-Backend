import os
import uuid
from datetime import datetime, timezone

import pytest

from app.services.history.crypto import Keyring, aad_for
from app.services.history.rotation import RotationReport, rotate_history_keys
from app.services.history.store import SnapshotRecord
from memory_store import InMemorySnapshotStore

pytestmark= pytest.mark.anyio

NOW= datetime(2026, 11, 30, tzinfo=timezone.utc)
OLD, NEW= os.urandom(32), os.urandom(32)


async def put(store, keyring, user="user-1", repository="repo-1", kind="dfd", content=b"the payload") -> SnapshotRecord:
    snapshot_id= str(uuid.uuid4())
    record= SnapshotRecord(id=snapshot_id, user_id=user, repository_id=repository, kind=kind, schema_version=1, created_at=NOW, expires_at=NOW,
                           commit_sha=None, branch=None, summary={}, crypto=keyring.seal(content, aad_for(snapshot_id, user, kind, 1)), payload_bytes=1)
    await store.insert(record)
    return record


def open_with(keyring, record):
    return keyring.open(record.crypto, aad_for(record.id, record.user_id, record.kind, record.schema_version))


async def test_every_record_of_every_user_moves_to_the_new_key_and_still_opens():
    store= InMemorySnapshotStore()
    ring_old= Keyring({"k1": OLD}, "k1")
    mine, theirs= await put(store, ring_old, user="user-1"), await put(store, ring_old, user="user-2", content=b"other")
    before= {record.id: record.crypto["ciphertext"] for record in (mine, theirs)}

    report= await rotate_history_keys(store, Keyring({"k1": OLD, "k2": NEW}, "k2"))

    assert report== RotationReport(total=2, rewrapped=2, current=0, failed=0)
    only_new= Keyring({"k2": NEW}, "k2")
    for record in (mine, theirs):
        stored= await store.get(record.user_id, record.repository_id, record.id)
        assert stored.crypto["key_id"]== "k2" and stored.crypto["ciphertext"]== before[record.id]
        assert open_with(only_new, stored) in (b"the payload", b"other")


async def test_records_already_on_the_active_key_are_left_alone():
    store= InMemorySnapshotStore()
    current= await put(store, Keyring({"k2": NEW}, "k2"))
    snapshot= dict(current.crypto)

    report= await rotate_history_keys(store, Keyring({"k1": OLD, "k2": NEW}, "k2"))

    assert report== RotationReport(total=1, rewrapped=0, current=1, failed=0)
    assert (await store.get("user-1", "repo-1", current.id)).crypto== snapshot


async def test_running_it_twice_changes_nothing_the_second_time():
    store= InMemorySnapshotStore()
    await put(store, Keyring({"k1": OLD}, "k1"))
    ring= Keyring({"k1": OLD, "k2": NEW}, "k2")

    await rotate_history_keys(store, ring)

    assert await rotate_history_keys(store, ring)== RotationReport(total=1, rewrapped=0, current=1, failed=0)


async def test_a_check_run_reports_what_would_change_and_changes_nothing():
    store= InMemorySnapshotStore()
    record= await put(store, Keyring({"k1": OLD}, "k1"))

    report= await rotate_history_keys(store, Keyring({"k1": OLD, "k2": NEW}, "k2"), dry_run=True)

    assert report== RotationReport(total=1, rewrapped=1, current=0, failed=0)
    assert (await store.get("user-1", "repo-1", record.id)).crypto["key_id"]== "k1"


async def test_a_check_run_also_verifies_the_records_already_on_the_active_key():
    store= InMemorySnapshotStore()
    ring= Keyring({"k2": NEW}, "k2")
    record= await put(store, ring)
    store._records[record.id].crypto["wrapped_key"]= b"\x00" * len(record.crypto["wrapped_key"])

    report= await rotate_history_keys(store, ring, dry_run=True)

    assert report.failed== 1


async def test_a_record_the_keys_cannot_open_is_reported_and_the_rest_still_rotate():
    store= InMemorySnapshotStore()
    good= await put(store, Keyring({"k1": OLD}, "k1"))
    lost= await put(store, Keyring({"k0": os.urandom(32)}, "k0"))
    tampered= await put(store, Keyring({"k1": OLD}, "k1"))
    store._records[tampered.id].user_id= "user-2"  # o registo foi mudado de dono: o AAD já não bate

    report= await rotate_history_keys(store, Keyring({"k1": OLD, "k2": NEW}, "k2"))

    assert report== RotationReport(total=3, rewrapped=1, current=0, failed=2)
    assert (await store.get("user-1", "repo-1", good.id)).crypto["key_id"]== "k2"
    assert (await store.get("user-1", "repo-1", lost.id)).crypto["key_id"]== "k0"


async def test_the_report_never_names_users_records_or_keys():
    store= InMemorySnapshotStore()
    await put(store, Keyring({"k0": os.urandom(32)}, "k0"), user="user-secret")

    report= await rotate_history_keys(store, Keyring({"k1": OLD}, "k1"))

    assert "user-secret" not in repr(report) and report.failed== 1
