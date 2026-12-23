from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.linddun.router import router as linddun_router
from app.routers import dfd, dfd_source, github, github_app, health, history, me, repositories, shared, teams
from app.services.guard import DfdGuard
from app.stride.router import router as stride_false_positives_router

def create_app() -> FastAPI:
    app = FastAPI(title="RepoPrint Backend")
    # O frontend (outra origem) chama esta API diretamente do navegador; sem isto o navegador bloqueia as respostas.
    # Só leitura (GET), sem cookies nem credenciais.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Accept", "Content-Type", "Authorization"],
        max_age=600,
    )
    app.state.guard = DfdGuard.from_settings(settings)
    app.include_router(github.router)
    app.include_router(github_app.router)
    app.include_router(health.router)
    app.include_router(me.router)
    app.include_router(repositories.router)
    app.include_router(history.router)
    app.include_router(teams.router)
    app.include_router(shared.router)
    app.include_router(dfd.router)
    app.include_router(dfd_source.router)
    app.include_router(linddun_router)
    app.include_router(stride_false_positives_router)

    @app.get("/health")
    async def root():
        return {"status": "ok"}

    return app


app = create_app()
