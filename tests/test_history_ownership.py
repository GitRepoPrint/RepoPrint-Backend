import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy.dialects import postgresql

from app.models import Repository, User
from app.routers import history as history_router
from app.routers.history import owned_repository, produce_dfd, produce_git

pytestmark= pytest.mark.anyio


class RecordingSession:
    def __init__(self, found=None):
        self.statements= []
        self.found= found

    async def scalar(self, statement):
        self.statements.append(statement)
        return self.found


async def test_the_real_ownership_query_filters_on_both_the_repository_and_its_owner():
    user, repository_id= User(id=uuid.uuid4()), uuid.uuid4()
    session= RecordingSession()

    with pytest.raises(HTTPException):
        await owned_repository(repository_id, user, session)

    compiled= session.statements[0].compile(dialect=postgresql.dialect())
    assert "repositories.id =" in str(compiled) and "repositories.user_id =" in str(compiled)
    assert repository_id in compiled.params.values() and user.id in compiled.params.values()


async def test_a_repository_that_is_not_yours_is_a_404_not_a_403():
    with pytest.raises(HTTPException) as error:
        await owned_repository(uuid.uuid4(), User(id=uuid.uuid4()), RecordingSession(found=None))

    assert error.value.status_code== 404


async def test_the_owner_gets_their_repository_back():
    repository= Repository(id=uuid.uuid4(), url="https://github.com/o/r")

    assert await owned_repository(repository.id, User(id=uuid.uuid4()), RecordingSession(found=repository)) is repository


async def test_with_a_real_database_only_the_owner_can_reach_a_repository(session):
    ana, bia= User(keycloak_sub="sub-ana", email="ana@example.com"), User(keycloak_sub="sub-bia", email="bia@example.com")
    session.add_all([ana, bia])
    await session.flush()
    repository= Repository(user_id=ana.id, url="https://github.com/o/r", provider="github", name="o/r")
    session.add(repository)
    await session.flush()

    assert (await owned_repository(repository.id, ana, session)).id== repository.id
    with pytest.raises(HTTPException) as error:
        await owned_repository(repository.id, bia, session)
    assert error.value.status_code== 404


async def test_the_dfd_producer_runs_the_same_analysis_as_get_dfd(monkeypatch):
    seen= {}

    async def fake_get_dfd(**kwargs):
        seen.update(kwargs)
        return {"nodes": []}

    monkeypatch.setattr(history_router.dfd_router, "get_dfd", fake_get_dfd)
    user, session, request= User(id=uuid.uuid4()), object(), object()
    repository= Repository(id=uuid.uuid4(), url="https://github.com/octo/app")

    assert await produce_dfd(request, user, session, repository)== {"nodes": []}
    assert seen== {"request": request, "url": "https://github.com/octo/app", "group_by": "directory", "user": user, "session": session}


async def test_the_git_producer_runs_the_same_analysis_as_get_activity(monkeypatch):
    seen= {}

    async def fake_activity(**kwargs):
        seen.update(kwargs)
        return {"total_commits": 1}

    monkeypatch.setattr(history_router.github_router, "get_activity", fake_activity)
    user, session= User(id=uuid.uuid4()), object()
    repository= Repository(id=uuid.uuid4(), url="https://github.com/octo/app")

    assert await produce_git(object(), user, session, repository)== {"total_commits": 1}
    assert seen== {"url": "https://github.com/octo/app", "user": user, "session": session}
