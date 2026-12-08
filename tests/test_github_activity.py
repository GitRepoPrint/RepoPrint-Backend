from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.services.github import GitHubError, canonical_repo_url, fetch_activity, get_activity, parse_repo_url
from main import app

from conftest import FakeGitHub, commit, pull

pytestmark= pytest.mark.anyio

NOW= datetime.now(timezone.utc)


def recent_sample():
    return [
        commit("alice", NOW - timedelta(days=1)),
        commit("alice", NOW - timedelta(days=2)),
        commit(None, NOW - timedelta(days=3), email="bob@example.com"),
        commit("carol", NOW - timedelta(days=4)),
        commit("dependabot[bot]", NOW - timedelta(days=5), bot=True),
    ]


async def test_counts_come_from_the_github_totals(install):
    install(FakeGitHub(sample=recent_sample(), closed=[pull(2), pull(10), pull(4), pull(5, merged=False)]))

    data= await fetch_activity("o", "r")

    assert data["total_commits"]== 1200
    assert data["raw_metrics"]["commits_last_90d"]== 5
    assert data["raw_metrics"]["commits_per_week_90d"]== 0.4
    assert data["raw_metrics"]["open_prs"]== 3
    assert data["open_issues"]== 7
    assert data["default_branch"]== "main"


async def test_thirty_day_count_is_read_from_the_sample_without_a_request(install):
    sample= [commit("ana", NOW - timedelta(days=d)) for d in (1, 10, 29, 31, 60, 89)]
    fake= install(FakeGitHub(sample=sample))

    data= await fetch_activity("o", "r")

    assert data["raw_metrics"]["commits_last_30d"]== 3
    assert since_counts(fake)== []


def since_counts(fake):
    return [c for c in fake.calls if c.url.path.endswith("/commits") and c.url.params.get("per_page")== "1" and "since" in c.url.params]


async def test_ninety_day_count_is_the_sample_size_without_an_extra_request(install):
    fake= install(FakeGitHub(sample=recent_sample(), last_90d=999))

    data= await fetch_activity("o", "r")

    assert data["raw_metrics"]["commits_last_90d"]== 5
    assert since_counts(fake)== []


@pytest.mark.parametrize(("size", "asked"), [(499, False), (500, True)])
async def test_ninety_day_count_is_asked_for_only_when_the_sample_hits_the_cap(install, size, asked):
    sample= [commit(f"user{i % 7}", NOW - timedelta(minutes=i)) for i in range(size)]
    fake= install(FakeGitHub(sample=sample, last_90d=812))

    data= await fetch_activity("o", "r")

    assert len(since_counts(fake))== (1 if asked else 0)
    assert data["raw_metrics"]["commits_last_90d"]== (812 if asked else size)


async def test_a_sample_beyond_the_cap_still_asks_for_the_exact_count(install):
    sample= [commit("ana", NOW - timedelta(minutes=i)) for i in range(640)]
    fake= install(FakeGitHub(sample=sample, last_90d=640))

    data= await fetch_activity("o", "r")

    assert data["contributors_window"]["commits_read"]== 500
    assert len(since_counts(fake))== 1
    assert data["raw_metrics"]["commits_last_90d"]== 640


async def test_every_request_made_is_recorded_with_a_reason(install):
    fake= install(FakeGitHub(sample=recent_sample(), closed=[pull(2)], reviews=[]))

    data= await fetch_activity("o", "r", "secret-token")

    trace= data["requests"]
    assert len(trace)== len(fake.calls)
    assert all(entry["why"] and entry["status"]== 200 for entry in trace)
    assert {entry["method"] for entry in trace}== {"GET", "POST"}
    assert any(entry["path"]== "/graphql" for entry in trace)
    assert "secret-token" not in str(trace)


async def test_the_trace_reaches_the_endpoint(install, signed_in):
    install(FakeGitHub(sample=recent_sample()))

    body= TestClient(app).get("/github/activity", params={"url": "https://github.com/o/r"}).json()

    assert body["requests"]
    assert {"method", "path", "query", "status", "why"} <= body["requests"][0].keys()
    assert "code_owners" not in body


async def test_active_contributors_leave_bots_out(install):
    install(FakeGitHub(sample=recent_sample()))

    data= await fetch_activity("o", "r")

    assert data["active_contributors"]== 3
    assert data["bots_excluded"]== 1
    assert data["contributors_window"]["complete"] is True
    assert data["contributors_window"]["commits_read"]== 5


async def test_window_is_marked_incomplete_when_the_sample_hits_the_cap(install):
    sample= [commit(f"user{i % 7}", NOW - timedelta(hours=i)) for i in range(500)]
    install(FakeGitHub(sample=sample))

    data= await fetch_activity("o", "r")

    window= data["contributors_window"]
    assert window["complete"] is False
    assert window["commits_read"]== 500
    assert window["since"]== NOW - timedelta(hours=499)
    assert data["active_contributors"]== 7


@pytest.mark.parametrize(
    ("hours", "expected"),
    [([2, 10, 4], 4.0), ([2, 4, 6, 8], 5.0), ([7], 7.0), ([1, 1, 500], 1.0)],
)
async def test_merge_time_is_the_median_of_merged_pull_requests(install, hours, expected):
    install(FakeGitHub(closed=[pull(h) for h in hours] + [pull(3, merged=False)]))

    data= await fetch_activity("o", "r")

    assert data["median_pr_merge_time"]== expected
    assert data["raw_metrics"]["merged_prs_sampled"]== len(hours)


async def test_merge_time_is_none_without_merged_pull_requests(install):
    install(FakeGitHub(closed=[pull(3, merged=False)]))

    data= await fetch_activity("o", "r")

    assert data["median_pr_merge_time"] is None
    assert data["raw_metrics"]["merged_prs_sampled"]== 0


async def test_repository_with_pull_requests_disabled_is_not_a_404(install):
    install(FakeGitHub(pulls=False, open_issues_count=4))

    data= await fetch_activity("o", "r")

    assert data["raw_metrics"]["open_prs"]== 0
    assert data["median_pr_merge_time"] is None
    assert data["open_issues"]== 4


async def test_empty_repository_is_a_422(install):
    install(FakeGitHub(empty=True))

    with pytest.raises(GitHubError) as error:
        await fetch_activity("o", "r")

    assert error.value.status== 422


async def test_missing_repository_is_a_404(install):
    install(FakeGitHub(missing=True))

    with pytest.raises(GitHubError) as error:
        await fetch_activity("o", "r")

    assert error.value.status== 404


async def test_rate_limit_is_a_429(install):
    install(FakeGitHub(limited=True))

    with pytest.raises(GitHubError) as error:
        await fetch_activity("o", "r")

    assert error.value.status== 429


async def test_second_request_inside_the_ttl_is_served_from_cache(install):
    fake= install(FakeGitHub(sample=recent_sample()))

    first= await get_activity("o", "r")
    calls_after_first= len(fake.calls)
    second= await get_activity("o", "r")

    assert first["cached"] is False
    assert second["cached"] is True
    assert len(fake.calls)== calls_after_first
    assert second["fetched_at"]== first["fetched_at"]
    assert second["refresh_available_at"]== first["fetched_at"] + timedelta(seconds=settings.activity_cache_ttl_seconds)
    assert second["total_commits"]== first["total_commits"]


async def test_cache_key_ignores_letter_case(install):
    install(FakeGitHub())

    await get_activity("Octo", "Repo")
    again= await get_activity("octo", "repo")

    assert again["cached"] is True


async def test_expired_entry_is_fetched_again(install, monkeypatch):
    fake= install(FakeGitHub())
    monkeypatch.setattr(settings, "activity_cache_ttl_seconds", 0)

    await get_activity("o", "r")
    calls_after_first= len(fake.calls)
    again= await get_activity("o", "r")

    assert again["cached"] is False
    assert len(fake.calls) > calls_after_first


async def test_errors_are_not_cached(install):
    fake= install(FakeGitHub(missing=True))

    with pytest.raises(GitHubError):
        await get_activity("o", "r")
    fake.missing= False
    data= await get_activity("o", "r")

    assert data["cached"] is False


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/octocat/Hello-World",
        "https://github.com/octocat/Hello-World.git",
        "https://github.com/octocat/Hello-World/",
        "https://github.com/octocat/Hello-World/tree/main/src",
    ],
)
def test_parse_repo_url_accepts_the_urls_the_frontend_sends(url):
    assert parse_repo_url(url)== ("octocat", "Hello-World")


@pytest.mark.parametrize(
    "url",
    ["https://github.com/octocat", "https://github.com/", "https://gitlab.com/a/b", "not a url"],
)
def test_parse_repo_url_rejects_other_urls(url):
    with pytest.raises(GitHubError) as error:
        parse_repo_url(url)

    assert error.value.status== 400


@pytest.mark.parametrize(
    "repository",
    ["octocat/Hello-World", "OctoCat/hello-world", "https://github.com/octocat/Hello-World.git", "https://www.github.com/octocat/Hello-World/"],
)
def test_canonical_repo_url_writes_a_repository_always_the_same_way(repository):
    assert canonical_repo_url(repository)== "https://github.com/octocat/hello-world"


@pytest.mark.parametrize("repository", ["octocat", "not a repository", "https://gitlab.com/a/b"])
def test_canonical_repo_url_rejects_what_is_not_a_repository(repository):
    with pytest.raises(GitHubError) as error:
        canonical_repo_url(repository)

    assert error.value.status== 400


def test_endpoint_returns_the_new_fields(install, signed_in):
    install(FakeGitHub(sample=recent_sample(), closed=[pull(2), pull(4)]))

    response= TestClient(app).get("/github/activity", params={"url": "https://github.com/o/r"})

    body= response.json()
    assert response.status_code== 200
    assert body["median_pr_merge_time"]== 3.0
    assert body["active_contributors"]== 3
    assert body["bots_excluded"]== 1
    assert body["cached"] is False
    assert {"fetched_at", "refresh_available_at", "contributors_window"} <= body.keys()


def test_endpoint_maps_an_empty_repository_to_422(install, signed_in):
    install(FakeGitHub(empty=True))

    response= TestClient(app).get("/github/activity", params={"url": "https://github.com/o/r"})

    assert response.status_code== 422
    assert response.json()["detail"]== "Repositório vazio"
