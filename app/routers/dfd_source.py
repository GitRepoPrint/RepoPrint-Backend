import asyncio
import re

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from app.models import User
from app.routers.common import github_errors, take_lease
from app.routers.dfd import resolve_private_token
from app.services.auth import get_current_user
from app.services.code_fetcher import archive_files, download_archive
from app.services.github import ensure_public, parse_repo_url
from app.services.submodules import valid_ref

router= APIRouter(prefix="/dfd/source", tags=["dfd"])

MAX_FILE_BYTES= 200_000
MAX_FILES= 500
MAX_TOTAL_BYTES= 20 * 1024 * 1024

SKIP_DIRS= {
    "node_modules", "vendor", "dist", "target", "out", ".git", ".venv", "venv", "env", "__pycache__", ".next", ".nuxt",
    "coverage", "third_party", "bower_components", "site-packages", ".idea", ".vscode", ".github",
    "docs", "doc", "documentation", "examples", "example", "samples", "sample",
    "test", "tests", "__tests__", "spec", "specs", "e2e", "fixtures", "testdata",
}
MANIFEST_NAMES= {
    "package.json", "pyproject.toml", "requirements.txt", "pom.xml", "build.gradle", "build.gradle.kts", "go.mod", "Cargo.toml",
}
COMPOSE= re.compile(r"^(docker-)?compose([.-][\w.-]+)?\.ya?ml$", re.IGNORECASE)
DOCKERFILE= re.compile(r"^dockerfile(\..+)?$|\.dockerfile$", re.IGNORECASE)
CONFIG= re.compile(r"^(application\.(ya?ml|properties)|\.env\.(example|sample|template)|example\.env)$", re.IGNORECASE)


def is_candidate(path: str) -> bool:
    parts= path.split("/")
    if any(part in SKIP_DIRS for part in parts[:-1]):
        return False
    name= parts[-1]
    return bool(COMPOSE.match(name) or DOCKERFILE.search(name) or name in MANIFEST_NAMES or CONFIG.match(name))


def read_config(archive) -> dict:
    tree: list[dict]= []
    files: dict[str, str]= {}
    total= 0
    truncated= False
    for path, size, read in archive_files(archive, MAX_FILE_BYTES):
        if not is_candidate(path):
            continue
        if len(files) >= MAX_FILES or total + size > MAX_TOTAL_BYTES:
            truncated= True
            continue
        data= read()
        if b"\0" in data[:8000]:
            continue
        tree.append({"path": path, "type": "blob", "size": len(data)})
        files[path]= data.decode("utf-8", errors="replace")
        total+= len(data)
    return {"tree": tree, "truncated": truncated, "files": files}


@router.get("")
async def source(
    request: Request,
    url: str= Query(...),
    ref: str | None= Query(None),
    user: User= Depends(get_current_user),
    session: AsyncSession= Depends(get_session),
):
    with github_errors():
        owner, repo= parse_repo_url(url)

    if ref is not None and not valid_ref(ref):
        raise HTTPException(400, "Branch inválido")

    guard= request.app.state.guard
    key= ("source", str(user.id), owner.lower(), repo.lower(), *((ref,) if ref else ()))
    cached= guard.cache.get(key)
    if cached is not None:
        return cached

    lease= await take_lease(request)
    try:
        token= await resolve_private_token(user, session, owner, repo)
        with github_errors():
            if not token:
                await ensure_public(owner, repo)
            archive= await (download_archive(owner, repo, token, ref) if ref else download_archive(owner, repo, token))
            try:
                result= await asyncio.to_thread(read_config, archive)
            finally:
                archive.close()
    except httpx.HTTPError:
        raise HTTPException(502, "Falha ao contactar o GitHub")
    finally:
        lease.release()
    guard.cache.set(key, result)
    return result
