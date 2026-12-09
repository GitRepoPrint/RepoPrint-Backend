import asyncio

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.session import get_session
from app.routers.history import _mongo
from app.services.auth import fetch_jwks

router= APIRouter(prefix="/health", tags=["health"])


@router.get("/db")
async def database_health(session: AsyncSession= Depends(get_session)):
    try:
        await session.execute(select(1))
    except (SQLAlchemyError, OSError):
        raise HTTPException(status_code=503, detail="Base de dados indisponível")
    return {"status": "ok"}


CHECK_TIMEOUT_SECONDS= 3


async def check_postgres(session: AsyncSession) -> str:
    await session.execute(select(1))
    return "ok"


async def check_keycloak() -> str:
    await fetch_jwks()
    return "ok"


async def check_mongo() -> str:
    if not settings.mongo_url:
        return "disabled"
    await _mongo().admin.command("ping")
    return "ok"


async def _run(check) -> str:
    """O resultado de uma verificação: "ok", "disabled" ou "failed: <tipo do erro>". Só o tipo do erro, nunca a mensagem: ela pode
    trazer endereços ou credenciais, e esta rota responde a quem a pedir."""
    try:
        return await asyncio.wait_for(check, CHECK_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        return "failed: timeout"
    except Exception as error:
        return f"failed: {type(error).__name__}"


@router.get("/ready")
async def ready(session: AsyncSession= Depends(get_session)):
    """Está tudo o que o backend precisa para funcionar? O PostgreSQL, o Keycloak (as chaves de assinatura dos tokens) e, se estiver
    configurado, o MongoDB do histórico. Responde 503 se alguma falhar, com o estado de cada uma. É o que o healthcheck do Docker
    usa: o `/health` simples só diz que o processo está vivo, e por isso não depende de ninguém."""
    names= ("postgres", "keycloak", "mongo")
    results= await asyncio.gather(_run(check_postgres(session)), _run(check_keycloak()), _run(check_mongo()))
    checks= dict(zip(names, results))
    healthy= all(value in ("ok", "disabled") for value in checks.values())
    return JSONResponse(status_code=200 if healthy else 503, content={"status": "ok" if healthy else "unavailable", "checks": checks})
