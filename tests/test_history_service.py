import os
from datetime import datetime, timedelta, timezone

import pytest

from app.services.history.codec import PayloadTooLarge
from app.services.history.crypto import HistoryCryptoError, Keyring
from app.services.history.kinds import KINDS, UnknownKind
from app.services.history.service import HistoryService, LimitReached
from app.services.history.store import InMemorySnapshotStore

pytestmark= pytest.mark.anyio

NOW= datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)


def evidence():
    return {"source": "code", "confidence": "high", "evidence": [{"file": "app/main.py"}]}


def graph(**changes):
    value= {
        "schema_version": "1", "repository": {"owner": "o", "repo": "r", "ref": None}, "level": "detail",
        "nodes": [
            {"id": "process:app", "kind": "process", "name": "app", "provenance": evidence(), "tags": [], "extra": {}},
            {"id": "process:web", "kind": "process", "name": "web", "provenance": evidence(), "tags": [], "extra": {}},
            {"id": "data_store:postgres", "kind": "data_store", "name": "Postgres", "provenance": evidence(), "tags": [], "extra": {}},
            {"id": "external_entity:github", "kind": "external_entity", "name": "GitHub", "provenance": evidence(), "tags": [], "extra": {}},
        ],
        "edges": [
            {"id": "a", "source": "process:app", "target": "data_store:postgres", "label": "SQL", "provenance": evidence(), "operations": [], "extra": {}},
            {"id": "b", "source": "process:app", "target": "external_entity:github", "label": "HTTPS", "provenance": evidence(), "operations": [], "extra": {}},
        ],
        "meta": {"producer": "backend-detail", "generated_at": NOW, "group_by": "directory",
                 "stats": {"files_parsed": 12, "files_with_syntax_errors": 0, "routes": 3, "flows": 1,
                           "languages": {"python": 10, "typescript": 2}, "unsupported_languages": {}, "sampled": True}},
        "extra": {"flows": []},
    }
    return {**value, **changes}


def activity(**changes):
    value= {
        "owner": "o", "repo": "r", "default_branch": "main", "total_commits": 120, "active_contributors": 4,
        "contributors_window": {"complete": True, "commits_read": 120, "since": NOW}, "bots_excluded": 1,
        "median_pr_merge_time": 6.5, "open_issues": 9, "fetched_at": NOW, "refresh_available_at": NOW, "cached": True,
        "raw_metrics": {}, "commit_sha": "deadbeef", "license": {"spdx_id": "MIT", "name": "MIT License"},
        "branches": {"names": ["main"], "total": 3, "protected": ["main"], "default_protected": True},
        "ci": {"provider": "github", "conclusion": "success", "passing": True, "ran_at": NOW},
        "weekly_commits": [1, 2], "punch_card": [[0, 1, 2]], "recent_prs": [{"number": 1, "hours": 2.0}],
        "contributors": [{"login": "ana", "commits": 90, "last_commit_at": NOW, "review_participation": None}],
        "code_owners": None, "reviews_sampled": 0,
    }
    return {**value, **changes}


class SpyKeyring(Keyring):
    opened= 0

    def open(self, sealed, aad):
        SpyKeyring.opened += 1
        return super().open(sealed, aad)


def make(store=None, *, keyring=None, **limits):
    store= store or InMemorySnapshotStore()
    keyring= keyring or SpyKeyring({"k1": os.urandom(32)}, "k1")
    service= HistoryService(store, keyring, retention_days=limits.get("retention_days", 365), max_per_repo=limits.get("max_per_repo", 50),
                            max_payload_bytes=limits.get("max_payload_bytes", 1_000_000), clock=lambda: NOW)
    SpyKeyring.opened= 0
    return service, store


# --- os tipos ------------------------------------------------------------------------------------------------------------


def test_dfd_and_git_are_the_kinds_available_today():
    assert set(KINDS)== {"dfd", "git"}


def test_the_dfd_summary_has_counts_and_no_names():
    summary= KINDS["dfd"].summarize(KINDS["dfd"].normalize(graph()))

    assert summary== {"nodes": 4, "edges": 2, "flows": 0, "processes": 2, "data_stores": 1, "external_entities": 1,
                      "files_parsed": 12, "routes": 3, "sampled": True, "languages": [{"name": "python", "files": 10}, {"name": "typescript", "files": 2}]}


def test_the_git_summary_has_the_headline_numbers():
    summary= KINDS["git"].summarize(KINDS["git"].normalize(activity()))

    assert summary== {"total_commits": 120, "active_contributors": 4, "median_pr_merge_time": 6.5, "open_issues": 9,
                      "ci_passing": True, "license": "MIT", "branches": 3}


def test_the_git_snapshot_leaves_out_the_cache_state():
    normalized= KINDS["git"].normalize(activity())

    assert "cached" not in normalized and "refresh_available_at" not in normalized
    assert normalized["total_commits"]== 120 and normalized["contributors"][0]["login"]== "ana"


def test_the_commit_and_branch_come_from_the_analysis():
    assert KINDS["git"].commit_sha(activity())== "deadbeef" and KINDS["git"].branch(activity())== "main"
    assert KINDS["dfd"].commit_sha(graph()) is None and KINDS["dfd"].branch(graph()) is None
    assert KINDS["dfd"].commit_sha(graph(repository={"owner": "o", "repo": "r", "ref": "abc"}))== "abc"


# --- o serviço -----------------------------------------------------------------------------------------------------------


async def test_creating_stores_an_encrypted_payload_and_a_readable_summary():
    service, store= make()

    [created]= await service.create("user-1", "repo-1", {"dfd": graph()})

    stored= await store.get("user-1", "repo-1", created.id)
    assert stored.kind== "dfd" and stored.summary["nodes"]== 4 and stored.schema_version== 1
    assert b"Postgres" not in stored.crypto["ciphertext"] and "Postgres" not in str(stored.summary)
    assert stored.created_at== NOW and stored.expires_at== NOW + timedelta(days=365)


async def test_opening_decrypts_the_payload_for_its_owner():
    service, _= make()
    [created]= await service.create("user-1", "repo-1", {"git": activity()})

    opened= await service.open("user-1", "repo-1", created.id)

    assert opened.record.kind== "git"
    assert opened.payload["total_commits"]== 120 and opened.payload["fetched_at"]== NOW


async def test_other_users_cannot_open_a_record():
    service, _= make()
    [created]= await service.create("user-1", "repo-1", {"dfd": graph()})

    assert await service.open("user-2", "repo-1", created.id) is None
    assert await service.open("user-1", "repo-2", created.id) is None
    assert SpyKeyring.opened== 0


async def test_listing_never_decrypts_anything():
    service, _= make()
    await service.create("user-1", "repo-1", {"dfd": graph(), "git": activity()})

    listed= await service.list("user-1", "repo-1")

    assert len(listed)== 2 and all(item.crypto is None for item in listed)
    assert SpyKeyring.opened== 0


async def test_a_payload_moved_to_another_record_cannot_be_opened():
    service, store= make()
    [first]= await service.create("user-1", "repo-1", {"dfd": graph()})
    [second]= await service.create("user-1", "repo-1", {"git": activity()})
    store._records[second.id].crypto= store._records[first.id].crypto

    with pytest.raises(HistoryCryptoError):
        await service.open("user-1", "repo-1", second.id)


async def test_a_payload_moved_to_another_user_cannot_be_opened():
    service, store= make()
    [mine]= await service.create("user-1", "repo-1", {"dfd": graph()})
    [theirs]= await service.create("user-2", "repo-1", {"dfd": graph()})
    store._records[theirs.id].crypto= store._records[mine.id].crypto

    with pytest.raises(HistoryCryptoError):
        await service.open("user-2", "repo-1", theirs.id)


async def test_the_limit_per_repository_is_enforced():
    service, store= make(max_per_repo=2)
    await service.create("user-1", "repo-1", {"dfd": graph(), "git": activity()})

    with pytest.raises(LimitReached):
        await service.create("user-1", "repo-1", {"dfd": graph()})
    assert await store.count("user-1", "repo-1")== 2
    await service.create("user-1", "repo-2", {"dfd": graph()})
    await service.create("user-2", "repo-1", {"dfd": graph()})


async def test_room_tells_whether_new_records_fit_before_any_work_is_done():
    service, _= make(max_per_repo=2)
    await service.create("user-1", "repo-1", {"dfd": graph()})

    assert await service.has_room("user-1", "repo-1", 1) is True
    assert await service.has_room("user-1", "repo-1", 2) is False


async def test_a_payload_over_the_limit_stores_nothing_at_all():
    service, store= make(max_payload_bytes=3000)

    with pytest.raises(PayloadTooLarge):
        await service.create("user-1", "repo-1", {"git": activity(), "dfd": graph(nodes=graph()["nodes"] * 200)})

    assert await store.count("user-1", "repo-1")== 0


async def test_an_unknown_kind_is_refused():
    service, _= make()

    with pytest.raises(UnknownKind):
        await service.create("user-1", "repo-1", {"stride": {}})


async def test_deleting_is_limited_to_the_owner():
    service, _= make()
    [created]= await service.create("user-1", "repo-1", {"dfd": graph()})

    assert await service.delete("user-2", "repo-1", created.id) is False
    assert await service.delete("user-1", "repo-1", created.id) is True
    assert await service.list("user-1", "repo-1")== []


async def test_after_rotating_the_key_new_records_use_it_and_old_ones_still_open():
    old, new= os.urandom(32), os.urandom(32)
    store= InMemorySnapshotStore()
    first, _= make(store, keyring=Keyring({"k1": old}, "k1"))
    [created]= await first.create("user-1", "repo-1", {"dfd": graph()})
    rotated, _= make(store, keyring=Keyring({"k1": old, "k2": new}, "k2"))
    [fresh]= await rotated.create("user-1", "repo-1", {"git": activity()})

    assert (await store.get("user-1", "repo-1", created.id)).crypto["key_id"]== "k1"
    assert (await store.get("user-1", "repo-1", fresh.id)).crypto["key_id"]== "k2"
    assert (await rotated.open("user-1", "repo-1", created.id)).payload["nodes"]
