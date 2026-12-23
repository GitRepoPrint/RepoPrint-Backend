import asyncio
import re
import statistics
from collections import Counter
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, quote, urlsplit
import httpx
from app.config import settings

MAX_COMMIT_PAGES= 5
WEEKS= 12
RECENT_PRS= 10
MAX_CONTRIBUTORS= 10
REVIEW_PRS= 50
REVIEWS_PER_PR= 30
REVIEWS_QUERY= """
query($owner: String!, $name: String!, $prs: Int!, $reviews: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequests(last: $prs, states: MERGED) {
      nodes { author { login } reviews(first: $reviews) { nodes { author { login } } } }
    }
  }
}
"""
WEEK_SECONDS= 7 * 24 * 3600
CI_PASSING= {"success": True, "failure": False, "timed_out": False, "startup_failure": False}
CI_RUNS= 50
CI_IGNORED_EVENTS= {"workflow_run", "dynamic"}  # notificações e automatismos do GitHub
SONAR_API= "https://sonarcloud.io"
SONAR_APP= "sonarqubecloud"
SONAR_KEY_RE= re.compile(r"[\w.:-]{1,400}", re.ASCII)
API = settings.github_api_url

REPO_RE= re.compile(
    r"^https?://(?:www\.)?github\.com/([\w-]+)/((?!\.{1,2}(?:\.git)?(?:/|$))[\w.-]+?)(?:\.git)?(?:/.*)?$", re.ASCII
)


class GitHubError(Exception):
    def __init__(self, status: int, message: str):
        self.status= status
        self.message= message
        
        
def parse_repo_url(url: str) -> tuple[str, str]:
    match= REPO_RE.match(url.strip())
    if not match:
        raise GitHubError(400, "URL não é válido")
    return match.group(1), match.group(2)


def canonical_repo_url(repository: str) -> str:
    """O repositório sempre escrito da mesma forma, como em `repositories.url`: aceita "owner/repo" ou um URL do GitHub."""
    owner, repo= parse_repo_url(repository if "://" in repository else f"https://github.com/{repository}")
    return f"https://github.com/{owner}/{repo}".lower()


def _headers(token: str | None= None) -> dict:
    headers= {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    token= token or settings.github_token
    if token:
        headers["Authorization"]= f"Bearer {token}"
    return headers


async def _get(client: httpx.AsyncClient, path: str, why: str= "", **params) -> httpx.Response:
    response= await client.get(path, params=params or None, extensions={"why": why})

    if response.status_code== 401:
        raise GitHubError(401, "Token do GitHub inválido")
    if response.status_code== 404:
        raise GitHubError(404, "Repositório não encontrado ou privado")
    if response.status_code== 409:
        raise GitHubError(422, "Repositório vazio")
    if response.status_code in (403, 429) and response.headers.get("x-ratelimit-remaining")== "0":
        raise GitHubError(429, "Rate limit do GitHub excedido")
    if response.is_error:
        raise GitHubError(502, f"GitHub respondeu {response.status_code}")
    return response


async def _count(client: httpx.AsyncClient, path: str, why: str= "", **params) -> int:
    count, _= await _count_head(client, path, why, **params)
    return count


async def _count_head(client: httpx.AsyncClient, path: str, why: str= "", **params) -> tuple[int, str | None]:
    response= await _get(client, path, why, per_page=1, **params)
    items= response.json()
    head= items[0].get("sha") if items else None
    last= response.links.get("last")
    if last:
        return int(re.search(r"[?&]page=(\d+)", last["url"]).group(1)), head
    return len(items), head


async def _paginate(client: httpx.AsyncClient, path: str, max_pages: int, why: str= "", **params) -> list[dict]:
    items: list[dict]= []
    url, query= path, {"per_page": 100, **params}
    
    for _ in range(max_pages):
        response= await _get(client, url, why, **query)
        items += response.json()
        next_page= response.links.get("next")
        if not next_page:
            break
        url, query= next_page["url"], {}
    return items


async def _or_none(call):
    try:
        return await call
    except GitHubError as e:
        if e.status== 404:
            return None
        raise


async def _optional(call):
    try:
        return await call
    except GitHubError as e:
        if e.status in (404, 502):
            return None
        raise


async def _branches(client: httpx.AsyncClient, base: str, default: str) -> dict:
    response= await _get(client, f"{base}/branches", "Branch names and which ones are protected, first 100", per_page=100)
    items= response.json()
    more= bool(response.links.get("next"))
    total= await _count(client, f"{base}/branches", "Branch total, from the Link header") if more else len(items)
    if more:
        protected= [b["name"] for b in await _paginate(client, f"{base}/branches", 1, "Protected branches, first 100", protected="true")]
    else:
        protected= [b["name"] for b in items if b.get("protected")]
    return {
        "names": [b["name"] for b in items],
        "total": total,
        "protected": protected,
        "default_protected": default in protected,
    }


async def _merged_reviews(client: httpx.AsyncClient, owner: str, repo: str) -> list[dict] | None:
    if "Authorization" not in client.headers:
        return None
    response= await client.post(
        "/graphql",
        json={"query": REVIEWS_QUERY, "variables": {"owner": owner, "name": repo, "prs": REVIEW_PRS, "reviews": REVIEWS_PER_PR}},
        extensions={"why": "Reviews on the last 50 merged pull requests, one GraphQL call"},
    )
    if response.status_code== 401:
        raise GitHubError(401, "Token do GitHub inválido")
    if response.is_error:
        return None
    body= response.json()
    if body.get("errors") or not body.get("data", {}).get("repository"):
        return None
    return body["data"]["repository"]["pullRequests"]["nodes"]


def review_participation(prs: list[dict], login: str) -> float | None:
    others= [p for p in prs if ((p.get("author") or {}).get("login")) != login]
    if not others:
        return None
    reviewed= sum(1 for p in others if any(((r.get("author") or {}).get("login")) == login for r in p["reviews"]["nodes"]))
    return round(reviewed / len(others) * 100, 1)


async def _ci(client: httpx.AsyncClient, base: str, branch: str) -> dict | None:
    """O estado do commit mais recente com resultado: falha se algum workflow falhou. Runs saltados ou cancelados não contam."""
    response= await _get(client, f"{base}/actions/runs", "Latest completed CI runs on the default branch", branch=branch, status="completed", per_page=CI_RUNS)
    runs= [run for run in response.json().get("workflow_runs") or [] if run.get("event") not in CI_IGNORED_EVENTS]
    if not runs:
        return None
    decisive= [run for run in runs if run.get("conclusion") in CI_PASSING]
    chosen= (decisive or runs)[0]
    latest: dict= {}
    for run in decisive:
        if run.get("head_sha")== chosen.get("head_sha"):
            latest.setdefault(run.get("workflow_id"), run)
    chosen= next((run for run in latest.values() if not CI_PASSING[run["conclusion"]]), chosen)
    conclusion= chosen.get("conclusion")
    return {
        "provider": "GitHub Actions",
        "conclusion": conclusion,
        "passing": CI_PASSING.get(conclusion),
        "ran_at": chosen.get("updated_at"),
    }


async def _sonar_project(client: httpx.AsyncClient, base: str, sha: str) -> str | None:
    response= await _get(client, f"{base}/commits/{sha}/check-runs", "Checks of the newest commit, to find its SonarCloud project", per_page=100)
    for run in response.json().get("check_runs") or []:
        if (run.get("app") or {}).get("slug")!= SONAR_APP:
            continue
        key= parse_qs(urlsplit(run.get("details_url") or "").query).get("id", [""])[0]
        if SONAR_KEY_RE.fullmatch(key):
            return key
    return None


async def _sonar_coverage(project: str, branch: str) -> float | None:
    """Cliente à parte: o token do GitHub não sai daqui."""
    try:
        async with httpx.AsyncClient(base_url=SONAR_API, timeout=10) as client:
            response= await client.get("/api/measures/component", params={"component": project, "metricKeys": "coverage", "branch": branch})
        if response.status_code!= 200:
            return None
        value= float(next(m["value"] for m in response.json()["component"]["measures"] if m["metric"]== "coverage"))
    except (httpx.HTTPError, ValueError, KeyError, TypeError, StopIteration):
        return None
    return value if 0 <= value <= 100 else None


async def _coverage(client: httpx.AsyncClient, base: str, sha: str | None, branch: str) -> float | None:
    project= await _optional(_sonar_project(client, base, sha)) if sha else None
    return await _sonar_coverage(project, branch) if project else None


def branch_rules(branch: str, detail: dict, rules: list[dict] | None) -> dict:
    classic= detail.get("protection") or {}
    hidden= bool(classic.get("enabled"))
    by_type: dict[str, list[dict]]= {}
    for rule in rules or []:
        by_type.setdefault(rule["type"], []).append(rule.get("parameters") or {})

    def enforced(kind: str) -> bool | None:
        if kind in by_type:
            return True
        return None if rules is None or hidden else False

    approvals= [p.get("required_approving_review_count", 0) for p in by_type.get("pull_request", [])]
    checks= None
    if rules is not None:
        named= set((classic.get("required_status_checks") or {}).get("contexts") or [])
        for params in by_type.get("required_status_checks", []):
            named.update(c["context"] for c in params.get("required_status_checks") or [])
        checks= sorted(named)
    return {
        "branch": branch,
        "protected": bool(detail.get("protected")),
        "pull_request_required": enforced("pull_request"),
        "required_approvals": max(approvals) if approvals else None,
        "required_checks": checks,
        "force_push_blocked": enforced("non_fast_forward"),
        "deletion_blocked": enforced("deletion"),
    }


async def _branch_rules(client: httpx.AsyncClient, base: str, branch: str) -> dict:
    path= quote(branch, safe="/")
    detail, rules= await asyncio.gather(
        _get(client, f"{base}/branches/{path}", "Default branch detail: classic protection and required checks"),
        _optional(_get(client, f"{base}/rules/branches/{path}", "Rulesets that apply to the default branch")),
    )
    return branch_rules(branch, detail.json(), rules.json() if rules is not None else None)


def _recorder(trace: list[dict]):
    async def record(response: httpx.Response) -> None:
        request= response.request
        trace.append({
            "method": request.method,
            "path": request.url.path,
            "query": dict(request.url.params),
            "status": response.status_code,
            "why": request.extensions.get("why", ""),
        })
    return record


def _committed(commit: dict) -> datetime:
    return _dt(commit["commit"]["committer"]["date"]).astimezone(timezone.utc)


def weekly_commits(sample: list[dict], now: datetime, since: datetime) -> list[int]:
    counts= [0] * WEEKS
    for commit in sample:
        week= int((now - _committed(commit)).total_seconds() // WEEK_SECONDS)
        if 0 <= week < WEEKS:
            counts[WEEKS - 1 - week]+= 1
    complete= min(WEEKS, int((now - since).total_seconds() // WEEK_SECONDS))
    return counts[WEEKS - complete:] if complete else []


def punch_card(sample: list[dict]) -> list[list[int]] | None:
    if not sample:
        return None
    grid= [[0] * 24 for _ in range(7)]
    for commit in sample:
        moment= _committed(commit)
        grid[(moment.weekday() + 1) % 7][moment.hour]+= 1
    return grid


def contributor_ranking(sample: list[dict]) -> list[dict]:
    people: dict[str, dict]= {}
    for item in sample:
        if _is_bot(item):
            continue
        moment= _committed(item)
        entry= people.setdefault(_author(item), {"login": (item["author"] or {}).get("login"), "commits": 0, "last_commit_at": moment})
        entry["commits"]+= 1
        entry["last_commit_at"]= max(entry["last_commit_at"], moment)
    ranked= sorted(people.values(), key=lambda p: (-p["commits"], -p["last_commit_at"].timestamp()))
    return ranked[:MAX_CONTRIBUTORS]


def recent_prs(closed: list[dict]) -> list[dict]:
    merged= sorted((p for p in closed if p["merged_at"]), key=lambda p: p["merged_at"])
    return [
        {"number": p["number"], "hours": round((_dt(p["merged_at"]) - _dt(p["created_at"])).total_seconds() / 3600, 1)}
        for p in merged[-RECENT_PRS:]
        if "number" in p
    ]


def _dt(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _author(commit: dict) -> str:
    return (commit["author"] or {}).get("login") or commit["commit"]["author"]["email"]


def _is_bot(commit: dict) -> bool:
    return (commit["author"] or {}).get("type")== "Bot"


async def fetch_repository(owner: str, repo: str, token: str | None= None) -> dict:
    async with httpx.AsyncClient(base_url=settings.github_api_url, headers=_headers(token), timeout=15, follow_redirects=True) as client:
        info= (await _get(client, f"/repos/{owner}/{repo}")).json()
    if info.get("private") and not token:
        raise GitHubError(404, "Repositório não encontrado ou privado")
    return {"full_name": info["full_name"], "private": bool(info.get("private")), "default_branch": info.get("default_branch")}


async def ensure_public(owner: str, repo: str) -> None:
    """Sem token do utilizador os pedidos levam o do servidor, que nunca pode abrir um repositório privado."""
    if settings.github_token:
        await fetch_repository(owner, repo)


async def fetch_activity(owner: str, repo: str, token: str | None= None) -> dict:
    now= datetime.now(timezone.utc)
    since_90= now - timedelta(days=90)
    since_30= now - timedelta(days=30)
    base= f"/repos/{owner}/{repo}"
    trace: list[dict]= []
    capped= MAX_COMMIT_PAGES * 100

    async with httpx.AsyncClient(base_url=settings.github_api_url, headers=_headers(token), timeout=15, follow_redirects=True, event_hooks={"response": [_recorder(trace)]}) as client:
        info, total_head, open_prs, commit_sample, closed_prs= await asyncio.gather(
            _get(client, base, "Repository info: license, stars, default branch, issues plus pull requests"),
            _count_head(client, f"{base}/commits", "Total commits and the newest commit, from a one item page"),
            _or_none(_count(client, f"{base}/pulls", "Open pull requests, from the Link header", state="open")),
            _paginate(client, f"{base}/commits", MAX_COMMIT_PAGES, "Commits of the last 90 days, up to 5 pages of 100", since=since_90.isoformat()),
            _or_none(_paginate(client, f"{base}/pulls", 1, "Last 100 closed pull requests, for merge times", state="closed", sort="updated", direction="desc")),
        )

        info= info.json()
        if info.get("private") and not token:
            raise GitHubError(404, "Repositório não encontrado ou privado")
        open_prs= open_prs or 0
        prs_readable= closed_prs is not None
        closed_prs= closed_prs or []
        total_commits, head_sha= total_head
        if len(commit_sample) >= capped:
            commits_90d= await _count(client, f"{base}/commits", "Commits of the last 90 days, counted because the sample hit the cap", since=since_90.isoformat())
        else:
            commits_90d= len(commit_sample)
        branches, ci, rules, merged_reviews, coverage= await asyncio.gather(
            _optional(_branches(client, base, info["default_branch"])),
            _optional(_ci(client, base, info["default_branch"])),
            _optional(_branch_rules(client, base, info["default_branch"])),
            _optional(_merged_reviews(client, owner, repo)),
            _coverage(client, base, head_sha, info["default_branch"]),
        )

    contributors= contributor_ranking(commit_sample)
    opened= Counter(((p.get("user") or {}).get("login") or "").lower() for p in closed_prs)
    for person in contributors:
        person["review_participation"]= review_participation(merged_reviews, person["login"]) if merged_reviews and person["login"] else None
        person["prs_made"]= opened[person["login"].lower()] if prs_readable and person["login"] else None

    merge_hours= [
        (_dt(p["merged_at"]) - _dt(p["created_at"])).total_seconds() / 3600
        for p in closed_prs
        if p["merged_at"]
        ]

    people= {_author(c) for c in commit_sample if not _is_bot(c)}
    bots= {_author(c) for c in commit_sample if _is_bot(c)}
    truncated= len(commit_sample) >= capped
    window_start= min(_dt(c["commit"]["committer"]["date"]) for c in commit_sample) if truncated else since_90

    return {
        "owner": owner,
        "repo": repo,
        "default_branch": info["default_branch"],
        "total_commits": total_commits,
        "active_contributors": len(people),
        "contributors_window": {"complete": not truncated, "commits_read": len(commit_sample), "since": window_start},
        "bots_excluded": len(bots),
        "median_pr_merge_time": round(statistics.median(merge_hours), 1) if merge_hours else None,
        # open_issues_count do GitHub inclui PRs abertos
        "open_issues": max(info["open_issues_count"] - open_prs, 0),
        "commit_sha": head_sha,
        "license": {"spdx_id": info["license"].get("spdx_id"), "name": info["license"].get("name")} if info.get("license") else None,
        "branches": branches,
        "ci": ci,
        "coverage": coverage,
        "weekly_commits": weekly_commits(commit_sample, now, window_start),
        "punch_card": punch_card(commit_sample),
        "recent_prs": recent_prs(closed_prs),
        "contributors": contributors,
        "reviews_sampled": len(merged_reviews or []),
        "branch_rules": rules,
        "requests": trace,
        "raw_metrics": {
            "commits_last_30d": sum(1 for c in commit_sample if _committed(c) >= since_30),
            "commits_last_90d": commits_90d,
            "commits_per_week_90d": round(commits_90d / (90 / 7), 1),
            "open_prs": open_prs,
            "merged_prs_sampled": len(merge_hours),
            "stars": info["stargazers_count"],
        },
    }


_cache: dict[str, tuple[datetime, dict]]= {}


async def get_activity(owner: str, repo: str, token: str | None= None, scope: str | None= None) -> dict:
    now= datetime.now(timezone.utc)
    ttl= timedelta(seconds=settings.activity_cache_ttl_seconds)
    for expired in [k for k, (stamp, _) in _cache.items() if now - stamp >= ttl]:
        del _cache[expired]

    key= f"{owner}/{repo}".lower()
    if token:
        key= f"{key}@{scope}"
    if key in _cache:
        stamp, data= _cache[key]
        return {**data, "fetched_at": stamp, "refresh_available_at": stamp + ttl, "cached": True}

    data= await fetch_activity(owner, repo, token)
    _cache[key]= (now, data)
    return {**data, "fetched_at": now, "refresh_available_at": now + ttl, "cached": False}
