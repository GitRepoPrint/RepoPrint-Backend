from fastapi.testclient import TestClient

from app.db.session import get_engine, get_session, get_sessionmaker
from main import app


class BrokenSession:
    async def execute(self, *args, **kwargs):
        raise OSError("sem ligação")


async def broken_session():
    yield BrokenSession()


def test_database_health_is_ok_when_the_database_answers(database):
    get_engine.cache_clear()
    get_sessionmaker.cache_clear()

    response= TestClient(app).get("/health/db")

    assert response.status_code== 200
    assert response.json()== {"status": "ok"}


def test_database_health_is_503_when_the_database_is_down():
    app.dependency_overrides[get_session]= broken_session
    try:
        response= TestClient(app).get("/health/db")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code== 503


def test_plain_health_does_not_need_the_database():
    assert TestClient(app).get("/health").json()== {"status": "ok"}


class TestReady:
    """GET /health/ready: o que o healthcheck do Docker pergunta. Cada dependência diz "ok", "disabled" ou "failed: <tipo>"."""

    @staticmethod
    def patch(monkeypatch, postgres="ok", keycloak="ok", mongo="ok"):
        from app.routers import health

        def result_of(value):
            async def check(*args):
                if isinstance(value, Exception):
                    raise value
                return value

            return check

        monkeypatch.setattr(health, "check_postgres", result_of(postgres))
        monkeypatch.setattr(health, "check_keycloak", result_of(keycloak))
        monkeypatch.setattr(health, "check_mongo", result_of(mongo))
        app.dependency_overrides[get_session]= broken_session  # nenhuma verificação a usa de verdade aqui

    @staticmethod
    def get():
        try:
            return TestClient(app).get("/health/ready")
        finally:
            app.dependency_overrides.clear()

    def test_everything_up_is_200(self, monkeypatch):
        self.patch(monkeypatch)
        response= self.get()
        assert response.status_code== 200
        assert response.json()== {"status": "ok", "checks": {"postgres": "ok", "keycloak": "ok", "mongo": "ok"}}

    def test_a_history_that_is_not_configured_does_not_fail_it(self, monkeypatch):
        self.patch(monkeypatch, mongo="disabled")
        response= self.get()
        assert response.status_code== 200
        assert response.json()["checks"]["mongo"]== "disabled"

    def test_one_dependency_down_is_503_and_names_which(self, monkeypatch):
        self.patch(monkeypatch, keycloak=ConnectionError("http://keycloak:8080 recusou"))
        response= self.get()
        assert response.status_code== 503
        body= response.json()
        assert body["status"]== "unavailable"
        assert body["checks"]== {"postgres": "ok", "keycloak": "failed: ConnectionError", "mongo": "ok"}

    def test_the_error_message_never_reaches_the_answer(self, monkeypatch):
        self.patch(monkeypatch, mongo=RuntimeError("mongodb://repoprint:segredo@mongo:27017"))
        assert "segredo" not in self.get().text

    def test_a_dependency_that_hangs_is_a_timeout_not_a_hang(self, monkeypatch):
        import asyncio
        from app.routers import health

        async def hangs(*args):
            await asyncio.sleep(60)

        self.patch(monkeypatch)
        monkeypatch.setattr(health, "check_mongo", hangs)
        monkeypatch.setattr(health, "CHECK_TIMEOUT_SECONDS", 0.05)
        response= self.get()
        assert response.status_code== 503
        assert response.json()["checks"]["mongo"]== "failed: timeout"

    def test_the_mongo_check_is_off_without_a_mongo_url(self, monkeypatch):
        import asyncio
        from app.routers import health

        monkeypatch.setattr(health.settings, "mongo_url", None)
        assert asyncio.run(health.check_mongo())== "disabled"
