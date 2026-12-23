import io
import re
import subprocess
import sys
import tarfile
import textwrap
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import main
from app.config import Settings, settings
from app.routers import dfd as dfd_router
from app.routers import dfd_source
from app.services import code_fetcher, submodules
from app.services.code_parser import parse_file
from app.services.github import GitHubError, parse_repo_url
from app.services.guard import DfdGuard

BACKEND= Path(__file__).resolve().parent.parent
REAL_CLIENT= httpx.AsyncClient


def archive_of(files: dict[str, bytes]) -> io.BytesIO:
    buffer= io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, content in files.items():
            info= tarfile.TarInfo(f"owner-repo-sha/{name}")
            info.size= len(content)
            tar.addfile(info, io.BytesIO(content))
    buffer.seek(0)
    return buffer


@pytest.fixture
def hub(monkeypatch):
    class Hub:
        private= True
        paths: list[str]= []

        def answer(self, request: httpx.Request) -> httpx.Response:
            self.paths.append(request.url.path)
            if request.url.path.endswith("/tarball"):
                return httpx.Response(200, content=archive_of({"app.py": b"import os\n", "Dockerfile": b"FROM python\n"}).getvalue())
            return httpx.Response(200, json={"full_name": "owner/repo", "private": self.private, "default_branch": "main"})

    fake= Hub()
    fake.paths= []
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **k: REAL_CLIENT(*a, **{**k, "transport": httpx.MockTransport(lambda request: fake.answer(request))}))
    return fake


class TestServerToken:
    def get(self):
        return TestClient(main.create_app()).get("/dfd", params={"url": "https://github.com/owner/repo"})

    def test_it_never_reads_a_private_repository_for_a_visitor(self, hub, monkeypatch):
        monkeypatch.setattr(settings, "github_token", "server-token")
        assert self.get().status_code == 404
        assert not any("tarball" in path for path in hub.paths)

    def test_it_still_reads_public_repositories(self, hub, monkeypatch):
        monkeypatch.setattr(settings, "github_token", "server-token")
        hub.private= False
        assert self.get().status_code == 200

    def test_without_it_there_is_no_extra_request(self, hub, monkeypatch):
        monkeypatch.setattr(settings, "github_token", None)
        assert self.get().status_code == 200
        assert hub.paths == ["/repos/owner/repo/tarball"]

    @pytest.mark.parametrize("path", ["/dfd", "/dfd/stream"])
    def test_an_expired_one_is_never_a_401_for_who_asks(self, hub, monkeypatch, path):
        monkeypatch.setattr(settings, "github_token", "server-token")
        hub.answer= lambda request: httpx.Response(401, json={})
        answer= TestClient(main.create_app()).get(path, params={"url": "https://github.com/owner/repo"})
        assert answer.status_code != 401 and '"status":401' not in answer.text
        assert "Token do GitHub" in answer.text

    @pytest.mark.anyio
    async def test_a_submodule_that_is_private_is_not_read_either(self, hub, monkeypatch):
        monkeypatch.setattr(settings, "github_token", "server-token")
        with pytest.raises(GitHubError) as error:
            await dfd_router._analyse_repository("owner", "repo", "directory", ref="a" * 40)
        assert error.value.status == 404


class TestRepositoryAddress:
    @pytest.mark.parametrize("url", [
        "https://github.com/../user", "https://github.com/owner/..", "https://github.com/owner/.", "https://github.com/../..",
        "https://github.com/owner/%2e%2e", "https://github.com/..%2fuser/x", "https://github.com/orgs?x=/y", "https://github.com/owner/...git",
    ])
    def test_a_path_that_leaves_the_repository_is_refused(self, url):
        with pytest.raises(GitHubError) as error:
            parse_repo_url(url)
        assert error.value.status == 400

    @pytest.mark.parametrize("url, expected", [
        ("https://github.com/pallets/flask", ("pallets", "flask")), ("https://github.com/o/a.b_c-d.git", ("o", "a.b_c-d")),
        ("http://www.github.com/o/.github/tree/main", ("o", ".github")), ("https://github.com/o_corp/r", ("o_corp", "r")),
        ("https://github.com/o/..r", ("o", "..r")),
    ])
    def test_real_names_still_work(self, url, expected):
        assert parse_repo_url(url) == expected

    @pytest.mark.parametrize("url", ["https://github.com/../user.git", "git@github.com:../user.git", "https://github.com/owner/..", "../..", "../..git"])
    def test_a_submodule_cannot_do_it_either(self, url):
        assert submodules.resolve_url(url, "parent") is None


class TestUnpackedSize:
    FILES= {"a.bin": bytes(600), "b.bin": bytes(600), "app.py": b"import os\n"}

    @pytest.mark.parametrize("read", [code_fetcher.read_archive, dfd_source.read_config])
    def test_an_archive_that_unpacks_to_too_much_is_refused(self, read, monkeypatch):
        monkeypatch.setattr(code_fetcher, "MAX_UNPACKED_BYTES", 1000)
        with pytest.raises(GitHubError) as error:
            read(archive_of(self.FILES))
        assert error.value.status == 413

    @pytest.mark.parametrize("read", [code_fetcher.read_archive, dfd_source.read_config])
    def test_a_normal_one_is_read(self, read):
        assert read(archive_of(self.FILES)) is not None


HOSTILE= {
    "open tags": ("a.php", "php", b"<form " * 170_000),
    "one long attribute": ("a.php", "php", b"<form " + b"a" * 1_000_000 + b">"),
    "long attributes": ("a.php", "php", (b"<form " + b"a" * 1900 + b">") * 500),
    "open scripts": ("a.php", "php", b"<script>" * 125_000),
    "open scripts and one close": ("a.php", "php", b"<script " * 125_000 + b"></script>"),
    "spaces in an import": ("a.js", "javascript", b"import" + b" " * 1_000_000 + b'"x";\n'),
    "spaces in a named import": ("a.js", "javascript", b"import {a," + b" " * 1_000_000 + b'b} from "x";\n'),
    "spaces in a python import": ("a.py", "python", b"from a import (b," + b" " * 1_000_000 + b"c)\n"),
    "one long name in a php import": ("a.php", "php", b"<?php use " + b"a" * 1_000_000 + b" b;"),
    "a long class header": ("A.java", "java", b"class A" + b" " * 500_000 + b"extends" + b" B" * 200_000 + b" {}"),
    "a long chain of calls": ("a.js", "javascript", b"app" + b".get('/x')" * 60_000 + b";\n"),
    "one deep expression": ("a.py", "python", b"x= " + b"-" * 200_000 + b"1\n"),
    "a view with no end": ("urls.py", "python", b"path('/x', '" + b".as_view(" * 100_000 + b"')\n"),
    "groups with no end": ("urls.py", "python", b"re_path('" + b"(?P<a>" * 160_000 + b"', view)\n"),
    "paths with no end": ("A.java", "java", b"class A { @GetMapping(\"" + b"path={" * 160_000 + b"\") void a() {} }"),
    "methods with no end": ("a.py", "python", b"app.add_url_rule('/x', '" + b"methods=[" * 100_000 + b"')\n"),
    "a route object with no end": ("a.js", "javascript", b"app.route({url: '/x', a: '" + b"method:[" * 120_000 + b"'});\n"),
    "a class header in many lines": ("A.java", "java", b"class A /*" + b" extends" * 120_000 + b"\n\n*/ {}"),
    "quotes in an annotation": ("A.java", "java", b"class A { @GetMapping(\"" + b'\\"' * 400_000 + b"\") void a() {} }"),
    "quotes in a decorator": ("a.py", "python", b"@app.get('''\"" + b'\\"' * 400_000 + b"''')\ndef a(): pass\n"),
}


@pytest.mark.parametrize("case", HOSTILE)
def test_a_hostile_file_does_not_hold_the_server(case):
    path, language, source= HOSTILE[case]
    script= textwrap.dedent("""
        import sys
        from app.services.code_parser import parse_file
        parse_file(sys.argv[1], sys.argv[2], sys.stdin.buffer.read())
    """)
    subprocess.run([sys.executable, "-c", script, path, language], input=source, cwd=BACKEND, timeout=15, check=True)


def test_the_template_scan_still_finds_forms_scripts_and_resources():
    source= b"""<?php ?><FORM method="post"
      action='/save' data-x=1><input name=a></form>
    <script src="https://cdn.a.io/x.js"></script><script type="module">fetch("https://api.b.io/v1")</script >"""
    found= parse_file("a.php", "php", source)
    assert [(form["method"], form["action"]) for form in found.html.forms] == [("POST", "/save")]
    assert (found.html.inputs, found.html.inline_scripts) == (1, 1)
    assert [resource["url"] for resource in found.html.resources] == ["https://cdn.a.io/x.js"]
    assert found.urls == ["https://api.b.io/v1"]


class TestClientAddress:
    def test_the_address_written_by_the_proxy_counts_and_not_the_one_the_client_sent(self):
        guard= DfdGuard.from_settings(Settings(trust_forwarded_for=True, _env_file=None))
        assert guard.client_id("10.0.0.1", "6.6.6.6, 9.9.9.9") == "9.9.9.9"


def test_a_page_may_only_read():
    answer= TestClient(main.create_app()).options(
        "/dfd", headers={"Origin": "http://localhost:3000", "Access-Control-Request-Method": "POST"}
    )
    assert "POST" not in re.split(r",\s*", answer.headers.get("access-control-allow-methods", ""))
