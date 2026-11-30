import uuid
from contextlib import contextmanager
from functools import lru_cache

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pymongo import AsyncMongoClient
from pymongo.errors import PyMongoError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.session import get_session
from app.models import Repository, User
from app.routers import dfd as dfd_router
from app.routers import github as github_router
from app.schemas.history import CreateSnapshotsIn, SnapshotDetailOut, SnapshotOut
from app.services import audit
from app.services.auth import get_current_user
from app.services.guard import RateLimiter
from app.services.history.codec import PayloadTooLarge
from app.services.history.crypto import HistoryCryptoError, HistoryNotConfigured, Keyring
from app.services.history.kinds import KINDS
from app.services.history.service import HistoryService, LimitReached
from app.services.history.store import COLLECTION, MongoSnapshotStore

router= APIRouter(prefix="/repositories/{repository_id}/history", tags=["history"])

UNAVAILABLE= "O histórico não está disponível"
NOT_FOUND= "Registo não encontrado"
# O que se devolve quando algo falha por dentro nunca leva detalhes (endereços, chaves, conteúdo): ficam fora das respostas
UNREADABLE= "O registo não pôde ser lido"


# --- de onde vêm as análises ---------------------------------------------------------------------------------------------
# São as mesmas funções que respondem a GET /dfd e GET /github/activity: o limite por cliente, a cache e o acesso a repositórios
# privados valem aqui também. Quem pede só diz que tipos quer guardar.


async def produce_dfd(request: Request, user: User, session: AsyncSession, repository: Repository) -> dict:
    return await dfd_router.get_dfd(request=request, url=repository.url, group_by="directory", user=user, session=session)


async def produce_git(request: Request, user: User, session: AsyncSession, repository: Repository) -> dict:
    return await github_router.get_activity(url=repository.url, user=user, session=session)


PRODUCERS= {"dfd": produce_dfd, "git": produce_git}


# --- dependências --------------------------------------------------------------------------------------------------------


async def owned_repository(
    repository_id: uuid.UUID, user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)
) -> Repository:
    """Só o dono vê o repositório; para os outros ele "não existe" (404, nunca 403: não se revela que existe)."""
    repository= await session.scalar(select(Repository).where(Repository.id== repository_id, Repository.user_id== user.id))
    if repository is None:
        raise HTTPException(404, "Repositório não encontrado")
    return repository


@lru_cache
def _mongo() -> AsyncMongoClient:
    return AsyncMongoClient(settings.mongo_url.get_secret_value(), serverSelectionTimeoutMS=3000, appname="repoprint-history")


async def optional_history_store() -> MongoSnapshotStore | None:
    """Para apagar e exportar não são precisas chaves (só se abre conteúdo cifrado ao ler um registo): basta haver MongoDB."""
    if not settings.mongo_url:
        return None
    return MongoSnapshotStore(_mongo()[settings.mongo_db][COLLECTION])


_indexed= False


async def get_history_service() -> HistoryService:
    """Sem MongoDB ou sem chaves o histórico não funciona (503): nunca se guarda nada sem cifrar."""
    global _indexed
    try:
        keyring= Keyring.from_settings(settings)
    except HistoryNotConfigured:
        raise HTTPException(503, UNAVAILABLE)
    store= MongoSnapshotStore(_mongo()[settings.mongo_db][COLLECTION])
    if not _indexed:
        with mongo_errors():
            await store.ensure_indexes()
        _indexed= True
    return HistoryService(
        store, keyring, retention_days=settings.history_retention_days,
        max_per_repo=settings.history_max_per_repo, max_payload_bytes=settings.history_max_payload_bytes,
    )


@contextmanager
def mongo_errors():
    try:
        yield
    except PyMongoError:
        raise HTTPException(503, UNAVAILABLE) from None


def _limiter(request: Request) -> RateLimiter:
    limiter= getattr(request.app.state, "history_limiter", None)
    if limiter is None:
        limiter= request.app.state.history_limiter= RateLimiter(settings.history_rate_limit, settings.history_rate_window_seconds)
    return limiter


def _ids(user: User, repository: Repository) -> tuple[str, str]:
    return str(user.id), str(repository.id)


# --- endpoints -----------------------------------------------------------------------------------------------------------


@router.post("/snapshots", response_model=list[SnapshotOut], status_code=201)
async def create_snapshots(
    body: CreateSnapshotsIn,
    request: Request,
    response: Response,
    repository: Repository= Depends(owned_repository),
    user: User= Depends(get_current_user),
    service: HistoryService= Depends(get_history_service),
    session: AsyncSession= Depends(get_session),
):
    wait= _limiter(request).check(str(user.id))
    if wait > 0:
        raise HTTPException(429, "Demasiados pedidos: tente mais tarde", headers={"Retry-After": str(int(wait) + 1)})
    user_id, repository_id= _ids(user, repository)
    with mongo_errors():
        has_room= await service.has_room(user_id, repository_id, len(body.kinds))
    if not has_room:
        raise HTTPException(409, "Limite de registos atingido: apague algum antes de guardar outro")
    # Primeiro produzem-se todas as análises; só se guarda se todas correram bem
    payloads= {kind: await PRODUCERS[kind](request, user, session, repository) for kind in body.kinds}
    try:
        with mongo_errors():
            created= await service.create(user_id, repository_id, payloads)
    except PayloadTooLarge:
        raise HTTPException(413, "A análise é demasiado grande para guardar")
    except LimitReached:
        raise HTTPException(409, "Limite de registos atingido: apague algum antes de guardar outro")
    audit.record(
        session, "history.created", user_id=user.id,
        details={"repository_id": repository_id, "kinds": body.kinds, "snapshot_ids": [record.id for record in created]},
    )
    await session.commit()
    response.headers["Cache-Control"]= "no-store"
    return created


@router.get("/snapshots", response_model=list[SnapshotOut])
async def list_snapshots(
    response: Response,
    kind: str | None= Query(None),
    repository: Repository= Depends(owned_repository),
    user: User= Depends(get_current_user),
    service: HistoryService= Depends(get_history_service),
):
    if kind is not None and kind not in KINDS:
        raise HTTPException(422, f"Tipos de análise válidos: {', '.join(KINDS)}")
    with mongo_errors():
        records= await service.list(*_ids(user, repository), kind)
    response.headers["Cache-Control"]= "no-store"
    return records


@router.get("/snapshots/{snapshot_id}", response_model=SnapshotDetailOut)
async def open_snapshot(
    snapshot_id: uuid.UUID,
    response: Response,
    repository: Repository= Depends(owned_repository),
    user: User= Depends(get_current_user),
    service: HistoryService= Depends(get_history_service),
    session: AsyncSession= Depends(get_session),
):
    user_id, repository_id= _ids(user, repository)
    try:
        with mongo_errors():
            opened= await service.open(user_id, repository_id, str(snapshot_id))
    except (HistoryCryptoError, PayloadTooLarge):
        raise HTTPException(500, UNREADABLE)
    if opened is None:
        raise HTTPException(404, NOT_FOUND)
    audit.record(session, "history.read", user_id=user.id, details={"repository_id": repository_id, "snapshot_id": opened.record.id})
    await session.commit()
    response.headers["Cache-Control"]= "no-store"
    return SnapshotDetailOut(**SnapshotOut.model_validate(opened.record).model_dump(), payload=opened.payload)


@router.delete("/snapshots/{snapshot_id}", status_code=204)
async def delete_snapshot(
    snapshot_id: uuid.UUID,
    repository: Repository= Depends(owned_repository),
    user: User= Depends(get_current_user),
    service: HistoryService= Depends(get_history_service),
    session: AsyncSession= Depends(get_session),
):
    user_id, repository_id= _ids(user, repository)
    with mongo_errors():
        deleted= await service.delete(user_id, repository_id, str(snapshot_id))
    if not deleted:
        raise HTTPException(404, NOT_FOUND)
    audit.record(session, "history.deleted", user_id=user.id, details={"repository_id": repository_id, "snapshot_id": str(snapshot_id)})
    await session.commit()
    return Response(status_code=204)
