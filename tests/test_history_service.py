import os
from datetime import datetime, timedelta, timezone

import pytest

from app.services.history.codec import PayloadTooLarge
from app.services.history.crypto import HistoryCryptoError, Keyring
from app.services.history.kinds import PARTS, InvalidPart, WrongRepository
from app.services.history.service import HistoryService
from app.services.history.store import InMemorySnapshotStore

pytestmark= pytest.mark.anyio

NOW= datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
STAMP= "2026-11-30T12:00:00Z"


def evidence():
    return {"source": "code", "confidence": "high", "evidence": [{"file": "app/main.py"}]}


def node(id, kind, name, **extra):
    return {"id": id, "kind": kind, "name": name, "provenance": evidence(), "tags": [], "extra": {}, **extra}


def graph(**changes):
    """O que o backend de análise de código devolve (o "detalhe"): componentes e ligações lidos do código, com estatísticas."""
    value= {
        "schema_version": "1", "repository": {"owner": "o", "repo": "r", "ref": None}, "level": "detail",
        "nodes": [
            node("process:app", "process", "app", path="app", extra={"files": 3}),
            node("process:web", "process", "web"),
            node("data_store:postgres", "data_store", "Postgres"),
            node("external_entity:github", "external_entity", "GitHub"),
        ],
        "edges": [
            {"id": "a", "source": "process:app", "target": "data_store:postgres", "label": "SQL", "provenance": evidence(), "operations": [], "extra": {}},
            {"id": "b", "source": "process:app", "target": "external_entity:github", "label": "HTTPS", "provenance": evidence(), "operations": [], "extra": {}},
        ],
        "meta": {"producer": "backend-detail", "generated_at": STAMP,
                 "stats": {"files_parsed": 12, "files_with_syntax_errors": 0, "routes": 3, "flows": 1,
                           "languages": {"python": 10, "typescript": 2}, "unsupported_languages": {}, "sampled": True}},
        "extra": {"flows": [{"id": "f1"}]},
    }
    return {**value, **changes}


def overview(**changes):
    """O que o navegador infere da configuração (o "overview"): menos componentes, e campos que só a interface conhece."""
    value= {
        "schema_version": "1", "repository": {"owner": "o", "repo": "r", "ref": None}, "level": "overview",
        "nodes": [node("process:app", "process", "app", path="app"), node("data_store:postgres", "data_store", "Postgres", technology="postgresql")],
        "edges": [{"id": "a", "source": "process:app", "target": "data_store:postgres", "label": "SQL", "provenance": evidence()}],
        "meta": {"producer": "browser-overview", "generated_at": STAMP, "inputs": ["docker-compose.yml", "Dockerfile"], "fallback": "application"},
    }
    return {**value, **changes}


def dfd(**changes):
    """A parte do diagrama de uma análise: tal como a página o usa (o overview, o código por cima e se a leitura ficou incompleta)."""
    return {"overview": overview(), "detail": graph(), "partial": False, **changes}


def big_graph(count= 300):
    """Muitos componentes diferentes (com o mesmo id repetido o diagrama não seria válido)."""
    nodes= [{"id": f"process:p{number}", "kind": "process", "name": f"p{number}", "provenance": evidence(), "tags": [], "extra": {}} for number in range(count)]
    return dfd(detail=graph(nodes=nodes, edges=[]))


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


def make(store=None, *, keyring=None, clock=None, **limits):
    store= store or InMemorySnapshotStore()
    keyring= keyring or SpyKeyring({"k1": os.urandom(32)}, "k1")
    service= HistoryService(store, keyring, retention_days=limits.get("retention_days", 365), max_per_repo=limits.get("max_per_repo", 50),
                            max_payload_bytes=limits.get("max_payload_bytes", 1_000_000), min_interval=limits.get("min_interval", timedelta(hours=1)),
                            clock=clock or (lambda: NOW))
    SpyKeyring.opened= 0
    return service, store


async def record(service, *, with_dfd=True, with_git=True, user="user-1", repository="repo-1", name="o/r"):
    parts= {}
    if with_dfd:
        parts["dfd"]= dfd()
    if with_git:
        parts["git"]= activity()
    return await service.record(user, repository, name, parts)


# --- as partes ----------------------------------------------------------------------------------------------------------


def test_the_parts_available_today_are_the_diagram_and_the_git_statistics():
    assert list(PARTS)== ["dfd", "git"]


def test_the_dfd_keeps_the_overview_and_the_code_detail_exactly_as_the_page_uses_them():
    normalized= PARTS["dfd"].normalize(dfd())

    assert set(normalized)== {"overview", "detail", "partial"} and normalized["partial"] is False
    assert normalized["overview"]["meta"]["fallback"]== "application" and normalized["overview"]["meta"]["inputs"]== ["docker-compose.yml", "Dockerfile"]
    assert normalized["overview"]["nodes"][1]["technology"]== "postgresql"
    assert normalized["detail"]["meta"]["stats"]["files_parsed"]== 12 and normalized["detail"]["extra"]== {"flows": [{"id": "f1"}]}
    assert normalized["detail"]["nodes"][0]["extra"]== {"files": 3}


def test_the_code_detail_is_optional_and_so_is_the_partial_flag():
    normalized= PARTS["dfd"].normalize({"overview": overview()})

    assert normalized["detail"] is None and normalized["partial"] is False
    assert PARTS["dfd"].normalize(dfd(detail=None, partial=True))["partial"] is True


def test_the_dfd_summary_has_counts_and_no_names():
    summary= PARTS["dfd"].summarize(PARTS["dfd"].normalize(dfd()))

    assert summary== {"nodes": 4, "edges": 2, "flows": 1, "processes": 2, "data_stores": 1, "external_entities": 1,
                      "files_parsed": 12, "routes": 3, "sampled": True, "languages": [{"name": "python", "files": 10}, {"name": "typescript", "files": 2}]}


def test_a_dfd_without_the_code_detail_still_has_a_summary_from_the_configuration():
    summary= PARTS["dfd"].summarize(PARTS["dfd"].normalize(dfd(detail=None)))

    assert summary["nodes"]== 2 and summary["edges"]== 1 and summary["processes"]== 1 and summary["data_stores"]== 1
    assert summary["files_parsed"]== 0 and summary["routes"]== 0 and summary["sampled"] is False and summary["languages"]== [] and summary["flows"]== 0


@pytest.mark.parametrize("broken", [
    {"schema_version": "2"},
    {"level": "full"},
    {"nodes": "many"},
    {"nodes": [{"id": "x", "kind": "robot", "name": "x", "provenance": evidence()}]},
    {"nodes": [{"id": "x", "kind": "process", "name": "x", "provenance": {"source": "code", "confidence": "high", "evidence": []}}]},
    {"edges": [{"id": "e", "source": "process:app", "target": "ghost", "label": "x", "provenance": evidence()}]},
    {"meta": {"producer": "hacker", "generated_at": STAMP}},
    {"meta": {}},
    {"repository": {"owner": "o"}},
])
def test_a_graph_with_the_wrong_shape_is_refused_whichever_one_it_is(broken):
    with pytest.raises(InvalidPart):
        PARTS["dfd"].normalize(dfd(overview=overview(**broken)))
    with pytest.raises(InvalidPart):
        PARTS["dfd"].normalize(dfd(detail=graph(**broken)))


@pytest.mark.parametrize("payload", ["a diagram", None, [], {}, {"detail": graph()}, {"overview": "x"}, {"overview": None}])
def test_a_dfd_without_a_valid_overview_is_refused(payload):
    with pytest.raises(InvalidPart):
        PARTS["dfd"].normalize(payload)


@pytest.mark.parametrize("partial", ["yes", 1, None, []])
def test_the_partial_flag_must_be_a_boolean(partial):
    with pytest.raises(InvalidPart):
        PARTS["dfd"].normalize(dfd(partial=partial))


def test_two_components_with_the_same_id_are_refused():
    nodes= overview()["nodes"]

    with pytest.raises(InvalidPart):
        PARTS["dfd"].normalize(dfd(overview=overview(nodes=[nodes[0], nodes[0]])))


def test_the_code_detail_must_be_about_the_same_repository_as_the_overview():
    with pytest.raises(InvalidPart):
        PARTS["dfd"].normalize(dfd(detail=graph(repository={"owner": "o", "repo": "other", "ref": None})))


def test_the_git_summary_has_the_headline_numbers():
    summary= PARTS["git"].summarize(PARTS["git"].normalize(activity()))

    assert summary== {"total_commits": 120, "active_contributors": 4, "median_pr_merge_time": 6.5, "open_issues": 9,
                      "ci_passing": True, "license": "MIT", "branches": 3}


def test_the_git_snapshot_leaves_out_the_cache_state():
    normalized= PARTS["git"].normalize(activity())

    assert "cached" not in normalized and "refresh_available_at" not in normalized
    assert normalized["total_commits"]== 120 and normalized["contributors"][0]["login"]== "ana"


def test_each_part_says_which_repository_it_is_about():
    assert PARTS["git"].repository(PARTS["git"].normalize(activity()))== "o/r"
    assert PARTS["dfd"].repository(PARTS["dfd"].normalize(dfd()))== "o/r"


# --- o serviço ----------------------------------------------------------------------------------------------------------


async def test_recording_makes_one_entry_with_everything_encrypted_and_a_readable_summary():
    service, store= make()

    snapshot, created= await record(service)

    assert created is True
    stored= await store.get("user-1", "repo-1", snapshot.id)
    assert stored.kind== "analysis" and stored.summary["parts"]== ["dfd", "git"]
    assert stored.summary["dfd"]["nodes"]== 4 and stored.summary["git"]["total_commits"]== 120
    assert b"Postgres" not in stored.crypto["ciphertext"] and "Postgres" not in str(stored.summary) and "ana" not in str(stored.summary)
    assert stored.commit_sha== "deadbeef" and stored.branch== "main"
    assert stored.created_at== NOW and stored.expires_at== NOW + timedelta(days=365)


async def test_the_entry_can_have_only_the_part_that_could_be_analyzed():
    service, _= make()

    snapshot, _ = await record(service, with_dfd=False)

    assert snapshot.summary["parts"]== ["git"] and "dfd" not in snapshot.summary


async def test_nothing_to_record_is_refused():
    service, _= make()

    with pytest.raises(InvalidPart):
        await service.record("user-1", "repo-1", "o/r", {})


async def test_an_unknown_part_is_refused():
    service, _= make()

    with pytest.raises(InvalidPart):
        await service.record("user-1", "repo-1", "o/r", {"stride": {}})


async def test_opening_decrypts_everything_for_the_owner():
    service, _= make()
    snapshot, _ = await record(service)

    opened= await service.open("user-1", "repo-1", snapshot.id)

    assert opened.payload["git"]["total_commits"]== 120 and opened.payload["git"]["fetched_at"]== NOW
    assert opened.payload["dfd"]["detail"]["nodes"][2]["name"]== "Postgres" and opened.payload["dfd"]["overview"]["meta"]["fallback"]== "application"
    assert opened.payload["dfd"]["partial"] is False


async def test_other_users_cannot_open_an_entry():
    service, _= make()
    snapshot, _ = await record(service)

    assert await service.open("user-2", "repo-1", snapshot.id) is None
    assert await service.open("user-1", "repo-2", snapshot.id) is None
    assert SpyKeyring.opened== 0


async def test_listing_never_decrypts_anything():
    service, _= make()
    await record(service)

    listed= await service.list("user-1", "repo-1")

    assert len(listed)== 1 and listed[0].crypto is None
    assert SpyKeyring.opened== 0


async def test_listing_ignores_entries_from_the_earlier_format():
    service, store= make()
    snapshot, _ = await record(service)
    store._records[snapshot.id].kind= "dfd"

    assert await service.list("user-1", "repo-1")== []


async def test_listing_and_opening_ignore_entries_saved_with_an_earlier_payload_format():
    service, store= make()
    snapshot, _ = await record(service)
    store._records[snapshot.id].schema_version= 0

    assert await service.list("user-1", "repo-1")== []
    assert await service.open("user-1", "repo-1", snapshot.id) is None


async def test_an_entry_in_an_earlier_format_does_not_stop_a_new_one_being_recorded():
    service, store= make()
    old, _ = await record(service)
    store._records[old.id].schema_version= 0

    _, created= await record(service)

    assert created is True


async def test_an_entry_about_another_repository_is_refused():
    service, store= make()

    with pytest.raises(WrongRepository):
        await service.record("user-1", "repo-1", "someone/else", {"dfd": dfd(), "git": activity()})
    with pytest.raises(WrongRepository):
        await service.record("user-1", "repo-1", "o/r", {"dfd": dfd(overview=overview(repository={"owner": "x", "repo": "y"}), detail=None), "git": activity()})
    assert await store.count("user-1", "repo-1")== 0


async def test_the_repository_name_is_compared_without_caring_about_capitals():
    service, _= make()

    _, created= await service.record("user-1", "repo-1", "O/R", {"git": activity()})

    assert created is True


async def test_a_payload_moved_to_another_entry_cannot_be_opened():
    service, store= make(min_interval=timedelta(0))
    first, _ = await record(service)
    second, _ = await service.record("user-1", "repo-1", "o/r", {"git": activity(commit_sha="other")})
    store._records[second.id].crypto= store._records[first.id].crypto

    with pytest.raises(HistoryCryptoError):
        await service.open("user-1", "repo-1", second.id)


async def test_a_payload_moved_to_another_user_cannot_be_opened():
    service, store= make()
    mine, _ = await record(service)
    theirs, _ = await record(service, user="user-2")
    store._records[theirs.id].crypto= store._records[mine.id].crypto

    with pytest.raises(HistoryCryptoError):
        await service.open("user-2", "repo-1", theirs.id)


async def test_a_payload_over_the_limit_stores_nothing():
    service, store= make(max_payload_bytes=3000)

    with pytest.raises(PayloadTooLarge):
        await service.record("user-1", "repo-1", "o/r", {"git": activity(), "dfd": big_graph()})

    assert await store.count("user-1", "repo-1")== 0


async def test_deleting_is_limited_to_the_owner():
    service, _= make()
    snapshot, _ = await record(service)

    assert await service.delete("user-2", "repo-1", snapshot.id) is False
    assert await service.delete("user-1", "repo-1", snapshot.id) is True
    assert await service.list("user-1", "repo-1")== []


# --- não repetir o que já se guardou --------------------------------------------------------------------------------------


async def test_the_same_commit_within_the_hour_is_not_recorded_again():
    now= [NOW]
    service, store= make(clock=lambda: now[0])
    first, _ = await record(service)
    now[0]= NOW + timedelta(minutes=59)

    again, created= await record(service)

    assert created is False and again.id== first.id
    assert await store.count("user-1", "repo-1")== 1


async def test_after_the_hour_the_same_commit_is_recorded_again():
    now= [NOW]
    service, store= make(clock=lambda: now[0])
    await record(service)
    now[0]= NOW + timedelta(minutes=61)

    _, created= await record(service)

    assert created is True and await store.count("user-1", "repo-1")== 2


async def test_a_new_commit_is_recorded_straight_away():
    service, store= make()
    await record(service)

    _, created= await service.record("user-1", "repo-1", "o/r", {"dfd": dfd(), "git": activity(commit_sha="cafe")})

    assert created is True and await store.count("user-1", "repo-1")== 2


async def test_an_earlier_entry_that_lacks_a_part_does_not_block_a_fuller_one():
    service, store= make()
    await record(service, with_dfd=False)

    _, created= await record(service)

    assert created is True and await store.count("user-1", "repo-1")== 2


async def test_a_fuller_entry_already_covers_a_smaller_one():
    service, _= make()
    first, _ = await record(service)

    again, created= await record(service, with_dfd=False)

    assert created is False and again.id== first.id


async def test_without_a_commit_there_is_nothing_to_compare_so_it_is_recorded():
    service, store= make()
    await service.record("user-1", "repo-1", "o/r", {"git": activity(commit_sha=None)})

    _, created= await service.record("user-1", "repo-1", "o/r", {"git": activity(commit_sha=None)})

    assert created is True and await store.count("user-1", "repo-1")== 2


async def test_other_users_and_repositories_do_not_share_the_check():
    service, _= make()
    await record(service)

    assert (await record(service, user="user-2"))[1] is True
    assert (await record(service, repository="repo-2"))[1] is True


# --- o histórico não enche -----------------------------------------------------------------------------------------------


async def test_when_the_history_is_full_the_oldest_entries_make_room_for_the_new_one():
    now= [NOW]
    service, store= make(max_per_repo=3, clock=lambda: now[0], min_interval=timedelta(0))
    ids= []
    for number in range(3):
        now[0]= NOW + timedelta(days=number)
        snapshot, _ = await service.record("user-1", "repo-1", "o/r", {"git": activity(commit_sha=f"c{number}")})
        ids.append(snapshot.id)

    now[0]= NOW + timedelta(days=3)
    newest, _ = await service.record("user-1", "repo-1", "o/r", {"git": activity(commit_sha="c3")})

    kept= [item.id for item in await service.list("user-1", "repo-1")]
    assert kept== [newest.id, ids[2], ids[1]]
    assert await store.count("user-1", "repo-1")== 3


async def test_making_room_never_touches_other_users_or_repositories():
    service, store= make(max_per_repo=1, min_interval=timedelta(0))
    other_user, _ = await record(service, user="user-2")
    other_repo, _ = await record(service, repository="repo-2")
    await service.record("user-1", "repo-1", "o/r", {"git": activity(commit_sha="a")})

    await service.record("user-1", "repo-1", "o/r", {"git": activity(commit_sha="b")})

    assert await store.get("user-2", "repo-1", other_user.id) is not None
    assert await store.get("user-1", "repo-2", other_repo.id) is not None


async def test_after_rotating_the_key_new_entries_use_it_and_old_ones_still_open():
    old, new= os.urandom(32), os.urandom(32)
    store= InMemorySnapshotStore()
    first, _ = make(store, keyring=Keyring({"k1": old}, "k1"))
    created, _ = await record(first)
    rotated, _ = make(store, keyring=Keyring({"k1": old, "k2": new}, "k2"), min_interval=timedelta(0))
    fresh, _ = await rotated.record("user-1", "repo-1", "o/r", {"git": activity(commit_sha="x")})

    assert (await store.get("user-1", "repo-1", created.id)).crypto["key_id"]== "k1"
    assert (await store.get("user-1", "repo-1", fresh.id)).crypto["key_id"]== "k2"
    assert (await rotated.open("user-1", "repo-1", created.id)).payload["dfd"]["detail"]["nodes"]
