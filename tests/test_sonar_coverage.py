import httpx
import pytest

from app.schemas.activity import ActivityMetrics
from app.services.github import fetch_activity
from conftest import FakeGitHub

pytestmark= pytest.mark.anyio


def check(app="sonarqubecloud", url="https://sonarcloud.io/dashboard?id=o_r&branch=main"):
    return {"app": {"slug": app}, "details_url": url}


def measure(value="98.1"):
    return {"component": {"key": "o_r", "measures": [{"metric": "coverage", "value": value}]}}


def sonar_calls(fake):
    return [call for call in fake.calls if call.url.host== "sonarcloud.io"]


async def test_coverage_comes_from_the_sonarcloud_project_of_the_newest_commit(install):
    fake= install(FakeGitHub(checks=[check("github-actions", "https://github.com/o/r/runs/1"), check()], sonar=measure()))

    data= await fetch_activity("o", "r", token="secret-token")

    assert data["coverage"]== 98.1
    assert ActivityMetrics.model_validate({**data, "fetched_at": "2026-12-23T00:00:00Z", "refresh_available_at": "2026-12-23T00:10:00Z", "cached": False}).coverage== 98.1
    [asked]= sonar_calls(fake)
    assert (asked.url.path, dict(asked.url.params))== ("/api/measures/component", {"component": "o_r", "metricKeys": "coverage", "branch": "main"})
    assert "authorization" not in asked.headers and "secret-token" not in str(asked.headers)
    assert all(entry["path"].startswith("/") and "sonarcloud" not in entry["path"] for entry in data["requests"])


@pytest.mark.parametrize("checks", [
    [],
    [check("github-actions")],
    [check("some-other-app", "https://sonarcloud.io/dashboard?id=someone_else")],
    [check(url="https://sonarcloud.io/dashboard")],
    [check(url="https://sonarcloud.io/dashboard?id=a%26b%3Dc")],
    [check(url=None)],
])
async def test_without_a_sonarcloud_project_nothing_is_asked(install, checks):
    fake= install(FakeGitHub(checks=checks, sonar=measure()))

    assert (await fetch_activity("o", "r"))["coverage"] is None
    assert sonar_calls(fake)== []


@pytest.mark.parametrize("answer", [
    httpx.Response(404, json={"errors": [{"msg": "not found"}]}),
    httpx.Response(500),
    httpx.Response(200, text="<html>"),
    httpx.Response(200, json={"component": {"measures": []}}),
    httpx.Response(200, json={"component": None}),
    httpx.Response(200, json=measure("n/a")),
    httpx.Response(200, json=measure("140")),
    httpx.Response(200, json=measure("nan")),
    httpx.ConnectError("down"),
])
async def test_a_sonarcloud_that_cannot_answer_leaves_coverage_unknown(install, answer):
    install(FakeGitHub(checks=[check()], sonar=answer))

    data= await fetch_activity("o", "r")

    assert data["coverage"] is None and data["total_commits"]== 1200


@pytest.mark.parametrize("status", [403, 404, 422])
async def test_checks_that_cannot_be_read_do_not_break_the_analysis(install, status):
    install(FakeGitHub(checks=status))

    assert (await fetch_activity("o", "r"))["coverage"] is None


async def test_no_coverage_is_zero_coverage(install):
    install(FakeGitHub(checks=[check()], sonar=measure("0.0")))

    assert (await fetch_activity("o", "r"))["coverage"]== 0.0
