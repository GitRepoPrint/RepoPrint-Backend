from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.services.github import WEEKS, fetch_activity, punch_card, recent_prs, weekly_commits
from main import app

from conftest import FakeGitHub, commit, pull

pytestmark= pytest.mark.anyio

NOW= datetime(2026, 11, 16, 12, 0, tzinfo=timezone.utc)
SHA= "a3f89c1d" * 5


def at(days, hour=12):
    return NOW - timedelta(days=days) + timedelta(hours=hour - 12)


async def test_head_commit_comes_from_the_total_request_without_an_extra_call(install):
    fake= install(FakeGitHub())

    data= await fetch_activity("o", "r")

    assert data["commit_sha"]== SHA
    assert len([call for call in fake.calls if call.url.path.endswith("/commits") and call.url.params.get("per_page")== "1" and "since" not in call.url.params])== 1


async def test_license_is_read_from_the_repository_info(install):
    install(FakeGitHub(license_="Apache-2.0"))

    data= await fetch_activity("o", "r")

    assert data["license"]== {"spdx_id": "Apache-2.0", "name": "Apache-2.0 License"}


async def test_a_repository_without_license_has_none(install):
    install(FakeGitHub(license_=None))

    assert (await fetch_activity("o", "r"))["license"] is None


async def test_branches_report_names_total_and_protection(install):
    install(FakeGitHub(branches=[{"name": "main", "protected": True}, {"name": "dev", "protected": False}, {"name": "release", "protected": True}]))

    data= await fetch_activity("o", "r")

    assert data["branches"]== {"names": ["main", "dev", "release"], "total": 3, "protected": ["main", "release"], "default_protected": True}


async def test_default_branch_not_protected(install):
    install(FakeGitHub(branches=[{"name": "main", "protected": False}, {"name": "stable", "protected": True}]))

    data= await fetch_activity("o", "r")

    assert data["branches"]["default_protected"] is False and data["branches"]["protected"]== ["stable"]


async def test_more_than_a_hundred_branches_use_the_total_and_the_protected_filter(install):
    many= [{"name": "main", "protected": True}] + [{"name": f"b{i}", "protected": i % 50== 0} for i in range(1, 150)]
    fake= install(FakeGitHub(branches=many))

    data= await fetch_activity("o", "r")

    assert data["branches"]["total"]== 150
    assert len(data["branches"]["names"])== 100
    assert data["branches"]["protected"][0]== "main" and "b50" in data["branches"]["protected"] and "b100" in data["branches"]["protected"]
    assert any(call.url.params.get("protected")== "true" for call in fake.calls)


@pytest.mark.parametrize("conclusion,passing", [("success", True), ("failure", False), ("timed_out", False), ("cancelled", None)])
async def test_ci_reports_the_latest_completed_run(install, conclusion, passing):
    install(FakeGitHub(ci=conclusion))

    data= await fetch_activity("o", "r")

    assert data["ci"]== {"provider": "GitHub Actions", "conclusion": conclusion, "passing": passing, "ran_at": "2026-10-20T10:00:00Z"}


def ci_run(workflow, conclusion, sha="new", event="push", at="2026-12-18T12:48:30Z"):
    return {"workflow_id": workflow, "conclusion": conclusion, "head_sha": sha, "event": event, "updated_at": at}


NOTIFY= ci_run(9, "skipped", event="workflow_run")


@pytest.mark.parametrize("runs, passing, conclusion", [
    ([NOTIFY, NOTIFY, ci_run(1, "success"), ci_run(2, "success")], True, "success"),
    ([NOTIFY, ci_run(1, "success"), ci_run(2, "failure")], False, "failure"),
    ([ci_run(9, "success", event="workflow_run"), ci_run(2, "failure")], False, "failure"),
    ([ci_run(2, "success"), ci_run(2, "failure")], True, "success"),
    ([ci_run(1, "success"), ci_run(1, "failure", sha="old")], True, "success"),
    ([ci_run(8, "success", event="dynamic"), ci_run(1, "failure", sha="old")], False, "failure"),
    ([ci_run(1, "cancelled"), ci_run(1, "success", sha="old")], True, "success"),
])
async def test_ci_status_comes_from_the_runs_that_say_something(install, runs, passing, conclusion):
    install(FakeGitHub(ci=runs))
    ci= (await fetch_activity("o", "r"))["ci"]
    assert (ci["passing"], ci["conclusion"])== (passing, conclusion)


async def test_ci_status_is_unknown_when_nothing_tested_the_code(install):
    install(FakeGitHub(ci=[NOTIFY, ci_run(8, "success", event="dynamic")]))
    assert (await fetch_activity("o", "r"))["ci"] is None


@pytest.mark.parametrize("options", [{"ci": None}, {"ci": "missing"}, {"actions_forbidden": True}])
async def test_ci_is_none_without_runs_or_access(install, options):
    install(FakeGitHub(**options))

    assert (await fetch_activity("o", "r"))["ci"] is None


async def test_optional_blocks_do_not_break_the_analysis_when_github_refuses(install):
    install(FakeGitHub(actions_forbidden=True, ci="missing"))

    data= await fetch_activity("o", "r")

    assert data["total_commits"]== 1200 and data["ci"] is None


async def test_the_run_stays_in_a_normal_number_of_requests(install):
    fake= install(FakeGitHub(sample=[commit("ana", datetime.now(timezone.utc) - timedelta(days=3))], closed=[pull(2)]))

    data= await fetch_activity("o", "r")

    assert len(fake.calls)== 10
    assert len(data["requests"])== 10


UNPROTECTED= [{"name": "main", "protected": False}]


async def test_a_branch_with_no_protection_says_no_to_every_rule(install):
    install(FakeGitHub(branches=UNPROTECTED, branch_protection={"enabled": False, "required_status_checks": {"contexts": []}}))

    data= await fetch_activity("o", "r")

    assert data["branch_rules"]== {
        "branch": "main",
        "protected": False,
        "pull_request_required": False,
        "required_approvals": None,
        "required_checks": [],
        "force_push_blocked": False,
        "deletion_blocked": False,
    }


async def test_rulesets_report_reviews_checks_and_blocked_pushes(install):
    rules= [
        {"type": "deletion", "parameters": None},
        {"type": "non_fast_forward"},
        {"type": "pull_request", "parameters": {"required_approving_review_count": 1}},
        {"type": "pull_request", "parameters": {"required_approving_review_count": 2}},
        {"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "test", "integration_id": 1}, {"context": "lint"}]}},
    ]
    install(FakeGitHub(rules=rules, branch_protection={"enabled": False, "required_status_checks": {"contexts": []}}))

    assert (await fetch_activity("o", "r"))["branch_rules"]== {
        "branch": "main",
        "protected": True,
        "pull_request_required": True,
        "required_approvals": 2,
        "required_checks": ["lint", "test"],
        "force_push_blocked": True,
        "deletion_blocked": True,
    }


async def test_classic_protection_hides_what_the_api_does_not_show(install):
    install(FakeGitHub(branch_protection={"enabled": True, "required_status_checks": {"contexts": ["ci", "cla"]}}))

    assert (await fetch_activity("o", "r"))["branch_rules"]== {
        "branch": "main",
        "protected": True,
        "pull_request_required": None,
        "required_approvals": None,
        "required_checks": ["ci", "cla"],
        "force_push_blocked": None,
        "deletion_blocked": None,
    }


async def test_a_ruleset_beside_classic_protection_still_reports_its_own_rules(install):
    install(FakeGitHub(rules=[{"type": "non_fast_forward"}], branch_protection={"enabled": True, "required_status_checks": {"contexts": ["ci"]}}))

    rules= (await fetch_activity("o", "r"))["branch_rules"]

    assert rules["force_push_blocked"] is True
    assert rules["pull_request_required"] is None and rules["deletion_blocked"] is None
    assert rules["required_checks"]== ["ci"]


async def test_unreadable_rulesets_leave_the_answers_unknown(install):
    install(FakeGitHub(rules_status=404, branch_protection={"enabled": False, "required_status_checks": {"contexts": []}}))

    rules= (await fetch_activity("o", "r"))["branch_rules"]

    assert rules["protected"] is True
    assert rules["pull_request_required"] is None and rules["force_push_blocked"] is None and rules["deletion_blocked"] is None
    assert rules["required_checks"] is None


async def test_branch_rules_are_none_when_the_default_branch_cannot_be_read(install):
    install(FakeGitHub(branches=[{"name": "other", "protected": False}]))

    data= await fetch_activity("o", "r")

    assert data["branch_rules"] is None and data["total_commits"]== 1200


def test_weekly_commits_bucket_by_full_weeks_oldest_first():
    sample= [commit("a", at(2)), commit("a", at(3)), commit("a", at(9)), commit("a", at(30)), commit("a", at(83)), commit("a", at(86))]

    weeks= weekly_commits(sample, NOW, NOW - timedelta(days=90))

    assert len(weeks)== WEEKS
    assert (weeks[11], weeks[10], weeks[7], weeks[0])== (2, 1, 1, 1)
    assert sum(weeks)== 5


def test_weekly_commits_drop_weeks_outside_a_truncated_window():
    sample= [commit("a", at(i * 0.08)) for i in range(500)]
    oldest= at(40)

    weeks= weekly_commits(sample, NOW, oldest)

    assert len(weeks)== 5
    assert sum(weeks)== len([i for i in range(500) if i * 0.08 < 35])


def test_weekly_commits_without_commits_are_zeros():
    assert weekly_commits([], NOW, NOW - timedelta(days=90))== [0] * WEEKS


def test_punch_card_uses_sunday_as_day_zero_and_utc_hours():
    sample= [
        commit("a", datetime(2026, 11, 15, 14, 5, tzinfo=timezone.utc)),
        commit("a", datetime(2026, 11, 16, 0, 59, tzinfo=timezone.utc)),
        commit("a", datetime(2026, 11, 16, 0, 1, tzinfo=timezone.utc)),
        commit("a", datetime(2026, 11, 21, 23, 0, tzinfo=timezone.utc)),
    ]

    grid= punch_card(sample)

    assert len(grid)== 7 and all(len(day)== 24 for day in grid)
    assert grid[0][14]== 1
    assert grid[1][0]== 2
    assert grid[6][23]== 1
    assert sum(sum(day) for day in grid)== len(sample)


def test_punch_card_is_none_without_commits():
    assert punch_card([]) is None


def test_recent_prs_are_the_latest_merged_in_chronological_order():
    closed= [pull(3, day=5), pull(1, merged=False, day=6), pull(7.25, day=2), pull(2, day=9)]
    numbers= [p["number"] for p in closed]

    result= recent_prs(closed)

    assert [p["number"] for p in result]== [numbers[2], numbers[0], numbers[3]]
    assert [p["hours"] for p in result]== [7.2, 3.0, 2.0]


def test_recent_prs_keep_only_the_last_ten():
    closed= [pull(1, day=i) for i in range(1, 16)]

    result= recent_prs(closed)

    assert len(result)== 10
    assert result[-1]["number"]== closed[-1]["number"]


async def test_activity_returns_the_new_blocks_end_to_end(install, signed_in):
    sample= [commit("ana", datetime.now(timezone.utc) - timedelta(days=5)), commit("bia", datetime.now(timezone.utc) - timedelta(days=20))]
    install(FakeGitHub(sample=sample, closed=[pull(2), pull(4)]))

    response= TestClient(app).get("/github/activity", params={"url": "https://github.com/o/r"})

    body= response.json()
    assert response.status_code== 200
    assert body["commit_sha"]== SHA
    assert body["license"]["spdx_id"]== "MIT"
    assert body["branches"]["default_protected"] is True
    assert body["ci"]["passing"] is True
    assert len(body["weekly_commits"])== WEEKS and sum(body["weekly_commits"])== 2
    assert sum(sum(day) for day in body["punch_card"])== 2
    assert [p["hours"] for p in body["recent_prs"]]== [2.0, 4.0]


from app.services.github import MAX_CONTRIBUTORS, contributor_ranking


def test_contributors_are_ranked_by_commits_with_the_last_commit():
    sample= [commit("ana", at(1)), commit("bia", at(2)), commit("ana", at(3)), commit("bia", at(4)), commit("ana", at(9)), commit("caio", at(5))]

    ranking= contributor_ranking(sample)

    assert [(p["login"], p["commits"]) for p in ranking]== [("ana", 3), ("bia", 2), ("caio", 1)]
    assert ranking[0]["last_commit_at"]== at(1)


def test_contributors_exclude_bots():
    sample= [commit("ana", at(1)), commit("dependabot[bot]", at(1), bot=True), commit("dependabot[bot]", at(2), bot=True)]

    assert [p["login"] for p in contributor_ranking(sample)]== ["ana"]


def test_equal_commit_counts_put_the_most_recent_first():
    sample= [commit("ana", at(5)), commit("bia", at(1))]

    assert [p["login"] for p in contributor_ranking(sample)]== ["bia", "ana"]


def test_authors_without_a_github_account_have_no_login_and_never_leak_the_email():
    sample= [commit(None, at(1), email="secret@example.com"), commit(None, at(2), email="secret@example.com"), commit(None, at(3), email="other@example.com")]

    ranking= contributor_ranking(sample)

    assert [(p["login"], p["commits"]) for p in ranking]== [(None, 2), (None, 1)]
    assert "example.com" not in str(ranking)


def test_only_the_top_contributors_are_kept():
    sample= [commit(f"dev{i}", at(1)) for i in range(MAX_CONTRIBUTORS + 5)]

    assert len(contributor_ranking(sample))== MAX_CONTRIBUTORS


def test_no_commits_means_no_contributors():
    assert contributor_ranking([])== []


async def test_the_endpoint_returns_contributors_without_emails(install, signed_in):
    sample= [commit("ana", datetime.now(timezone.utc) - timedelta(days=2), email="ana@secret.example"), commit(None, datetime.now(timezone.utc) - timedelta(days=3), email="ghost@secret.example")]
    install(FakeGitHub(sample=sample))

    response= TestClient(app).get("/github/activity", params={"url": "https://github.com/o/r"})

    body= response.json()
    assert [p["login"] for p in body["contributors"]]== ["ana", None]
    assert all(p["commits"]== 1 and p["last_commit_at"] for p in body["contributors"])
    assert "secret.example" not in response.text


async def test_contributors_count_the_pull_requests_they_opened_among_the_closed_ones(install):
    sample= [commit("Ana", datetime.now(timezone.utc) - timedelta(days=2)), commit("bia", datetime.now(timezone.utc) - timedelta(days=3)), commit(None, datetime.now(timezone.utc) - timedelta(days=4))]
    install(FakeGitHub(sample=sample, closed=[pull(2, author="ana"), pull(3, author="ANA"), pull(1, merged=False, author="ana"), pull(4, author="caio")]))

    data= await fetch_activity("o", "r")

    made= {p["login"]: p["prs_made"] for p in data["contributors"]}
    assert made== {"Ana": 3, "bia": 0, None: None}


async def test_pull_requests_made_are_unknown_when_the_closed_ones_cannot_be_read(install):
    install(FakeGitHub(sample=[commit("ana", datetime.now(timezone.utc) - timedelta(days=2))], pulls=False))

    data= await fetch_activity("o", "r")

    assert data["contributors"][0]["prs_made"] is None
