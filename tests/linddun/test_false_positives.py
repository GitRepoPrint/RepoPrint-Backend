import uuid

import pytest
from sqlalchemy import func, select

from app.linddun.models import LinddunFalsePositive

from test_auth import bearer, client, keycloak, make_token

pytestmark= pytest.mark.anyio

URL= "/linddun/false-positives"
REPOSITORY= "https://github.com/o/r"
THREAT= {
    "threat_id": "L1",
    "component_id": "external_entity:client->process:app/auth:HTTP requests",
    "component_name": "User → auth",
    "category": "Linking",  # o texto da carta não se guarda
    "evidence": [{"detail": "POST /login", "file": "app/auth.py", "line": 12}],
}
BIA= {"sub": "sub-2", "email": "bia@example.com"}


def headers(**token_args):
    return bearer(make_token(**token_args))


async def mark(client, repository="O/R", reason="é um proxy interno", threat=THREAT, **who):
    return await client.post(URL, json={"repository": repository, "threat": threat, "reason": reason}, headers=headers(**who))


async def listed(client, repository="o/r", **who):
    return await client.get(URL, params={"repository": repository}, headers=headers(**who))


async def test_everything_needs_a_session(client):
    assert (await client.get(URL, params={"repository": "o/r"})).status_code== 401
    assert (await client.post(URL, json={"repository": "o/r", "threat": THREAT})).status_code== 401
    assert (await client.delete(f"{URL}/{uuid.uuid4()}")).status_code== 401


async def test_a_mark_counts_only_for_who_made_it(client):
    created= await mark(client)
    assert created.status_code== 201
    assert created.json()== {"id": created.json()["id"], "threat_id": "L1", "component_id": THREAT["component_id"], "reason": "é um proxy interno", "marked_by": "you", "author": None, "can_undo": True}

    assert (await listed(client)).json()== [created.json()]
    assert (await listed(client, **BIA)).json()== []


async def test_two_users_can_mark_the_same_threat(client):
    mine= (await mark(client)).json()
    theirs= (await mark(client, reason="outro motivo", **BIA)).json()

    assert mine["id"]!= theirs["id"]
    assert (await listed(client)).json()== [mine]
    assert (await listed(client, **BIA)).json()== [theirs]


async def test_the_repository_is_the_same_however_it_is_written(client):
    for repository in ("o/r", "O/R", REPOSITORY, f"{REPOSITORY}.git"):
        assert (await mark(client, repository)).status_code== 201
        assert len((await listed(client, repository)).json())== 1


async def test_marking_again_updates_instead_of_duplicating(client, session):
    first= await mark(client)
    second= await mark(client, reason="outro motivo")

    assert second.json()["id"]== first.json()["id"]
    assert second.json()["reason"]== "outro motivo"
    assert await session.scalar(select(func.count()).select_from(LinddunFalsePositive))== 1


async def test_the_evidence_is_kept_for_later_analysis(client, session):
    await mark(client)
    saved= await session.scalar(select(LinddunFalsePositive))
    assert saved.repository== REPOSITORY
    assert saved.threat["evidence"]== THREAT["evidence"]
    assert "category" not in saved.threat


async def test_only_who_made_it_can_undo_it(client):
    created= (await mark(client)).json()
    assert (await client.delete(f"{URL}/{created['id']}", headers=headers(**BIA))).status_code== 404
    assert len((await listed(client)).json())== 1

    assert (await client.delete(f"{URL}/{created['id']}", headers=headers())).status_code== 204
    assert (await listed(client)).json()== []
    assert (await client.delete(f"{URL}/{created['id']}", headers=headers())).status_code== 404


@pytest.mark.parametrize("threat", [None, {}, {**THREAT, "threat_id": "X9"}, {**THREAT, "component_id": ""}])
async def test_an_invalid_threat_is_rejected(client, threat):
    assert (await mark(client, threat=threat)).status_code== 422


async def test_an_invalid_repository_is_rejected(client):
    assert (await mark(client, "not a repository")).status_code== 400


@pytest.mark.parametrize("path", ["/linddun?url=https://github.com/o/r", "/linddun/catalog"])
async def test_the_analysis_is_no_longer_here(client, path):
    assert (await client.get(path)).status_code== 404
