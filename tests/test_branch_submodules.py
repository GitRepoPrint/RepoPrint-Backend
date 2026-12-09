import types

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.config import Settings, settings
from app.routers import dfd as dfd_router
from app.schemas.dfd import DfdGraph
from app.services import code_fetcher as fetcher
from app.services import submodules
from app.services.code_fetcher import FetchResult, SourceFile
from app.services.github import GitHubError
from app.services.guard import DfdGuard
from main import app
from tests.test_code_fetcher import API, RAW, Fake, blob
from tests.test_dfd_schema import FILES, archive_of

pytestmark= pytest.mark.anyio

GITMODULES= '''[submodule "backend"]
\tpath = services/backend
\turl = https://github.com/acme/backend.git
[submodule "web"]
\tpath = web
\turl = git@github.com:acme/web.git
[submodule "rel"]
\tpath = libs/rel
\turl = ../rel.git
[submodule "gl"]
\tpath = libs/gl
\turl = https://gitlab.com/acme/gl.git
'''

LINKS= [
    {"path": "services/backend", "sha": "b" * 40},
    {"path": "web", "sha": "w" * 40},
    {"path": "libs/rel", "sha": "r" * 40},
    {"path": "libs/gl", "sha": "g" * 40},
    {"path": "libs/ghost", "sha": "x" * 40},
]


class TestRefValidation:
    @pytest.mark.parametrize("ref", ["main", "feature/login", "release-1.2", "v1.0.0", "a" * 40])
    def test_normal_refs_pass(self, ref):
        assert submodules.valid_ref(ref)

    @pytest.mark.parametrize("ref", ["", "-rf", "a..b", "a b", "a//b", "x/", "bad.lock", "a;b", "a" * 201, "../etc", "/abs", "a?b"])
    def test_odd_refs_are_refused(self, ref):
        assert not submodules.valid_ref(ref)


class TestReadingGitmodules:
    def test_every_supported_url_form_is_resolved(self):
        found= {s.path: s for s in submodules.find_submodules(LINKS, GITMODULES, "acme")}
        assert (found["services/backend"].owner, found["services/backend"].repo)== ("acme", "backend")
        assert (found["web"].owner, found["web"].repo)== ("acme", "web")
        assert (found["libs/rel"].owner, found["libs/rel"].repo)== ("acme", "rel")

    def test_other_hosts_and_unlisted_links_are_kept_with_a_reason(self):
        found= {s.path: s for s in submodules.find_submodules(LINKS, GITMODULES, "acme")}
        assert found["libs/gl"].reason== submodules.UNSUPPORTED_HOST
        assert found["libs/ghost"].reason== submodules.NOT_LISTED
        assert found["libs/gl"].owner is None

    def test_without_a_gitmodules_file_every_link_is_unlisted(self):
        found= submodules.find_submodules(LINKS, None, "acme")
        assert {s.reason for s in found}== {submodules.NOT_LISTED}

    def test_the_pinned_commit_is_kept(self):
        found= {s.path: s for s in submodules.find_submodules(LINKS, GITMODULES, "acme")}
        assert found["web"].sha== "w" * 40


class TestListingWithARef:
    @pytest.fixture(autouse=True)
    def per_file_fetching(self, monkeypatch):
        monkeypatch.setattr(settings, "dfd_fetch_method", "auto")
        monkeypatch.setattr(settings, "github_token", None)

    async def test_a_ref_goes_to_the_listing_and_the_raw_urls(self):
        fake= Fake([blob("app/main.py")], raw_handler=lambda request: httpx.Response(200, content=b"x= 1"))
        await fetcher.fetch_repository_files("o", "r", client=fake.client(), ref="feature/x")
        assert any("/git/trees/feature%2Fx" in url for url in fake.requests)
        assert any(url.startswith(f"{RAW}/o/r/feature/x/app/main.py") for url in fake.requests)

    async def test_without_a_ref_it_still_reads_head(self):
        fake= Fake([blob("app/main.py")], {"app/main.py": b"x= 1"})
        await fetcher.fetch_repository_files("o", "r", client=fake.client())
        assert any("/git/trees/HEAD" in url for url in fake.requests)

    async def test_gitlinks_and_the_gitmodules_blob_are_found(self):
        entries= [blob("app/main.py"), {"path": ".gitmodules", "type": "blob", "size": 40, "sha": "gm"}, {"path": "web", "type": "commit", "sha": "w" * 40}]

        class WithBlobs(Fake):
            def __call__(self, request):
                if "/git/blobs/gm" in str(request.url):
                    self.requests.append(str(request.url))
                    assert request.headers["accept"]== "application/vnd.github.raw+json"
                    return httpx.Response(200, text=GITMODULES)
                return super().__call__(request)

        fake= WithBlobs(entries, {"app/main.py": b"x= 1"})
        result= await fetcher.fetch_repository_files("o", "r", client=fake.client())
        assert result.gitlinks== [{"path": "web", "sha": "w" * 40}]
        assert result.gitmodules== GITMODULES

    async def test_without_gitlinks_the_gitmodules_is_never_read(self):
        fake= Fake([blob("app/main.py"), {"path": ".gitmodules", "type": "blob", "size": 40, "sha": "gm"}], {"app/main.py": b"x= 1"})
        result= await fetcher.fetch_repository_files("o", "r", client=fake.client())
        assert result.gitlinks== []
        assert not any("/git/blobs/" in url for url in fake.requests)


def fetch_result(files: dict, links: list[dict] | None= None, gitmodules: str | None= None) -> FetchResult:
    sources= [SourceFile(path, "python", text.encode()) for path, text in files.items()]
    return FetchResult(sources, len(sources), False, False, "tree", links or [], gitmodules)


@pytest.fixture
def repos(monkeypatch):
    calls: list[tuple]= []
    tokens: list[tuple]= []
    parent_links= [{"path": "services/backend", "sha": "b" * 40}, {"path": "libs/gl", "sha": "g" * 40}, {"path": "web", "sha": "w" * 40}]
    modules= '[submodule "b"]\n\tpath = services/backend\n\turl = https://github.com/acme/backend\n[submodule "w"]\n\tpath = web\n\turl = https://github.com/acme/web\n[submodule "g"]\n\tpath = libs/gl\n\turl = https://gitlab.com/acme/gl\n'

    async def fake_fetch(owner, repo, *, progress=None, token=None, archive_loader=None, ref=None):
        calls.append((owner, repo, ref, token))
        if repo== "web":
            raise GitHubError(404, "Repositório não encontrado ou privado")
        if repo== "backend":
            return fetch_result(FILES)
        return fetch_result({"main.py": "import requests\nrequests.get('https://api.example.com/x')\n"}, parent_links, modules)

    async def token_for(owner, repo):
        tokens.append((owner, repo))
        return "tok-" + repo if repo== "backend" else None

    monkeypatch.setattr(dfd_router, "fetch_repository_files", fake_fetch)
    return types.SimpleNamespace(calls=calls, tokens=tokens, token_for=token_for)


class TestAnalysingSubmodules:
    async def test_switched_off_they_are_only_listed(self, repos):
        result= await dfd_router._analyse_repository("acme", "umbrella", "directory")
        info= {s["path"]: s for s in result["meta"]["stats"]["submodules"]}
        assert set(info)== {"services/backend", "web", "libs/gl"}
        assert not any(s["analyzed"] for s in info.values())
        assert info["libs/gl"]["reason"]== submodules.UNSUPPORTED_HOST
        assert info["services/backend"]["repo"]== "acme/backend"
        assert [c[:2] for c in repos.calls]== [("acme", "umbrella")]
        DfdGraph.model_validate(result)

    async def test_switched_on_each_one_is_read_at_its_pinned_commit_with_its_own_token(self, repos):
        result= await dfd_router._analyse_repository("acme", "umbrella", "directory", submodules_on=True, submodule_token=repos.token_for)
        assert ("acme", "backend", "b" * 40, "tok-backend") in repos.calls
        assert repos.tokens== [("acme", "backend"), ("acme", "web")]
        info= {s["path"]: s for s in result["meta"]["stats"]["submodules"]}
        assert info["services/backend"]["analyzed"] is True and info["services/backend"]["files_parsed"]== 4
        assert info["web"]["reason"]== submodules.NOT_FOUND and info["web"]["analyzed"] is False
        assert info["libs/gl"]["reason"]== submodules.UNSUPPORTED_HOST

    async def test_the_graphs_are_joined_under_a_node_per_submodule(self, repos):
        result= await dfd_router._analyse_repository("acme", "umbrella", "directory", submodules_on=True, submodule_token=repos.token_for)
        DfdGraph.model_validate(result)
        ids= {n["id"]: n for n in result["nodes"]}
        group= ids["process:services/backend"]
        assert group["tags"]== ["submodule"] and group["extra"]["submodule"]["repo"]== "acme/backend"
        assert ids["process:services/backend/app/api"]["parent"]== "process:services/backend"
        assert ids["process:services/backend/app/api"]["path"]== "services/backend/app/api"
        assert "process:app/api" not in ids
        assert {"data_store:postgresql", "external_entity:api.stripe.com"} <= set(ids)
        node_ids= set(ids)
        assert all(e["source"] in node_ids and e["target"] in node_ids for e in result["edges"])

    async def test_flows_point_at_the_prefixed_nodes(self, repos):
        result= await dfd_router._analyse_repository("acme", "umbrella", "directory", submodules_on=True, submodule_token=repos.token_for)
        ids= {n["id"] for n in result["nodes"]}
        flows= result["extra"]["flows"]
        assert flows and all(f["process"] in ids and f["file"].startswith("services/backend/") for f in flows)
        assert all(f["id"].startswith("services/backend: ") for f in flows)
        assert all(step in ids for f in flows for r in f["resources"] for step in r["path"])

    async def test_only_the_first_eight_are_analysed(self, repos, monkeypatch):
        many= [{"path": f"m{i:02d}", "sha": "a" * 40} for i in range(10)]
        text= "".join(f'[submodule "m{i:02d}"]\n\tpath = m{i:02d}\n\turl = https://github.com/acme/m{i:02d}\n' for i in range(10))

        async def fake_fetch(owner, repo, *, progress=None, token=None, archive_loader=None, ref=None):
            return fetch_result({"main.py": "x= 1\n"}, many if repo== "umbrella" else None, text if repo== "umbrella" else None)

        monkeypatch.setattr(dfd_router, "fetch_repository_files", fake_fetch)
        result= await dfd_router._analyse_repository("acme", "umbrella", "directory", submodules_on=True)
        info= result["meta"]["stats"]["submodules"]
        assert sum(s["analyzed"] for s in info)== 8
        assert [s["reason"] for s in info if not s["analyzed"]]== [submodules.OVER_LIMIT] * 2

    async def test_the_ref_is_recorded_in_the_result(self, repos):
        result= await dfd_router._analyse_repository("acme", "umbrella", "directory", ref="feature/x")
        assert result["repository"]["ref"]== "feature/x"
        assert repos.calls[0][2]== "feature/x"

    async def test_a_repository_without_submodules_has_no_list(self, monkeypatch):
        async def fake_fetch(owner, repo, **_):
            return fetch_result(FILES)

        monkeypatch.setattr(dfd_router, "fetch_repository_files", fake_fetch)
        result= await dfd_router._analyse_repository("o", "r", "directory", submodules_on=True)
        assert result["meta"]["stats"].get("submodules") is None


class TestTheEndpoint:
    @pytest.fixture
    def downloads(self, monkeypatch):
        calls= []

        async def fake_download(owner, repo, token=None, ref=None):
            calls.append((owner, repo, ref))
            return archive_of(FILES)

        monkeypatch.setattr(dfd_router, "download_archive", fake_download)
        return calls

    def test_a_ref_reaches_the_download_and_the_result(self, downloads):
        response= TestClient(app).get("/dfd", params={"url": "https://github.com/o/r", "ref": "feature/x"})
        assert response.status_code== 200
        assert ("o", "r", "feature/x") in downloads
        assert response.json()["repository"]["ref"]== "feature/x"

    def test_a_bad_ref_is_a_400_and_downloads_nothing(self, downloads):
        response= TestClient(app).get("/dfd", params={"url": "https://github.com/o/r", "ref": "a..b"})
        assert response.status_code== 400
        assert downloads== []

    def test_the_stream_refuses_a_bad_ref_too(self, downloads):
        response= TestClient(app).get("/dfd/stream", params={"url": "https://github.com/o/r", "ref": "x y"})
        assert response.status_code== 400

    def test_each_ref_has_its_own_cache_entry(self, downloads):
        client= TestClient(app)
        params= {"url": "https://github.com/cache/refs"}
        client.get("/dfd", params=params)
        client.get("/dfd", params={**params, "ref": "dev"})
        client.get("/dfd", params={**params, "ref": "dev"})
        assert [c[2] for c in downloads]== [None, "dev"]

    def test_without_a_session_the_submodule_switch_is_ignored(self, downloads):
        response= TestClient(app).get("/dfd", params={"url": "https://github.com/o/sub", "submodules": "true"})
        assert response.status_code== 200
        assert response.json()["meta"]["stats"].get("submodules") is None


def request_with(guard: DfdGuard):
    return types.SimpleNamespace(app=types.SimpleNamespace(state=types.SimpleNamespace(guard=guard)), client=None, headers={})


class TestAdmission:
    async def test_a_result_with_submodules_is_cached_for_that_user_only(self):
        guard= DfdGuard.from_settings(Settings(_env_file=None, dfd_rate_limit=0))
        mine= types.SimpleNamespace(id="u-1")
        other= types.SimpleNamespace(id="u-2")
        request= request_with(guard)

        first= await dfd_router._admit(request, "https://github.com/acme/umbrella", "directory", mine, None, True)
        assert first.key[:2]== ("private", "u-1")
        first.lease.release()
        guard.cache.set(first.key, {"marker": 1})

        again= await dfd_router._admit(request, "https://github.com/acme/umbrella", "directory", mine, None, True)
        assert again.cached== {"marker": 1}
        stranger= await dfd_router._admit(request, "https://github.com/acme/umbrella", "directory", other, None, True)
        assert stranger.cached is None
        stranger.lease.release()
        anonymous= await dfd_router._admit(request, "https://github.com/acme/umbrella", "directory", None, None, False)
        assert anonymous.cached is None
        anonymous.lease.release()

    async def test_a_public_result_is_not_reused_when_submodules_are_asked(self):
        guard= DfdGuard.from_settings(Settings(_env_file=None, dfd_rate_limit=0))
        user= types.SimpleNamespace(id="u-1")
        guard.cache.set(("acme", "umbrella", "directory"), {"marker": "public"})
        admission= await dfd_router._admit(request_with(guard), "https://github.com/acme/umbrella", "directory", user, None, True)
        assert admission.cached is None
        admission.lease.release()

    async def test_the_ref_is_part_of_the_key(self):
        guard= DfdGuard.from_settings(Settings(_env_file=None, dfd_rate_limit=0))
        request= request_with(guard)
        plain= await dfd_router._admit(request, "https://github.com/a/b", "directory", None)
        dev= await dfd_router._admit(request, "https://github.com/a/b", "directory", None, "dev")
        assert plain.key== ("a", "b", "directory") and dev.key== ("a", "b", "directory", "dev", False)
        plain.lease.release()
        dev.lease.release()

    async def test_a_bad_ref_is_refused_before_any_slot_is_taken(self):
        with pytest.raises(HTTPException) as error:
            await dfd_router._admit(request_with(DfdGuard.from_settings(Settings(_env_file=None, dfd_rate_limit=0))), "https://github.com/a/b", "directory", None, "a..b")
        assert error.value.status_code== 400
