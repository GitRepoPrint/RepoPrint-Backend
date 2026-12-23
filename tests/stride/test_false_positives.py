import uuid

import pytest
from sqlalchemy import func, select

from app.models import AuditLog
from app.stride.models import StrideFalsePositive

from test_account import deleted_in_keycloak
from test_auth import bearer, client, keycloak, make_token

pytestmark= pytest.mark.anyio

URL= "/stride/false-positives"
REPOSITORY= "https://github.com/o/r"
THREAT= {
    "threat_id": "STRIDE-S-01",
    "component_id": "process:app/auth",
    "component_name": "app/auth",
    "file_path": "app/auth.py",
    "category": "Spoofing",
    "title": "Missing authentication",  # o texto da regra não se guarda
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
    assert created.json()== {"id": created.json()["id"], "threat_id": "STRIDE-S-01", "component_id": "process:app/auth", "reason": "é um proxy interno", "marked_by": "you", "author": None, "can_undo": True}

    assert (await listed(client)).json()== [created.json()]
    assert (await listed(client, **BIA)).json()== []


async def test_two_users_can_mark_the_same_threat(client):
    mine= (await mark(client)).json()
    theirs= (await mark(client, reason="outro motivo", **BIA)).json()

    assert mine["id"]!= theirs["id"]
    assert (await listed(client)).json()== [mine]
    assert (await listed(client, **BIA)).json()== [theirs]


async def test_the_repository_is_the_same_however_it_is_written(client):
    for repository in ("o/r", "O/R", REPOSITORY, f"{REPOSITORY}.git", f"{REPOSITORY}/"):
        assert (await mark(client, repository)).status_code== 201
        assert len((await listed(client, repository)).json())== 1


async def test_a_mark_is_per_repository(client):
    await mark(client)
    assert (await listed(client, "o/other")).json()== []


async def test_marking_again_updates_instead_of_duplicating(client, session):
    first= await mark(client)
    second= await mark(client, reason="outro motivo")

    assert second.json()["id"]== first.json()["id"]
    assert second.json()["reason"]== "outro motivo"
    assert await session.scalar(select(func.count()).select_from(StrideFalsePositive))== 1


async def test_the_evidence_is_kept_for_later_analysis(client, session):
    await mark(client)
    saved= await session.scalar(select(StrideFalsePositive))
    assert saved.repository== REPOSITORY
    assert (saved.component_name, saved.file_path)== ("app/auth", "app/auth.py")
    assert saved.threat["evidence"]== THREAT["evidence"]
    assert saved.threat["category"]== "Spoofing"
    assert "title" not in saved.threat


async def test_only_who_made_it_can_undo_it(client):
    created= (await mark(client)).json()
    assert (await client.delete(f"{URL}/{created['id']}", headers=headers(**BIA))).status_code== 404
    assert len((await listed(client)).json())== 1

    assert (await client.delete(f"{URL}/{created['id']}", headers=headers())).status_code== 204
    assert (await listed(client)).json()== []
    assert (await client.delete(f"{URL}/{created['id']}", headers=headers())).status_code== 404


async def test_marking_and_undoing_are_audited(client, session):
    created= (await mark(client)).json()
    await client.delete(f"{URL}/{created['id']}", headers=headers())

    logs= list(await session.scalars(select(AuditLog).where(AuditLog.action.like("stride.%")).order_by(AuditLog.timestamp)))
    assert [log.action for log in logs]== ["stride.false_positive_marked", "stride.false_positive_removed"]
    assert all(log.details== {"threat_id": "STRIDE-S-01"} for log in logs)


@pytest.mark.parametrize("threat", [
    None, {},
    {**THREAT, "threat_id": "L1"},
    {**THREAT, "threat_id": "STRIDE-X-01"},
    {**THREAT, "threat_id": "STRIDE-S-1"},
    {**THREAT, "component_id": ""},
    {**THREAT, "category": "Linking"},
])
async def test_an_invalid_threat_is_rejected(client, threat):
    assert (await mark(client, threat=threat)).status_code== 422


async def test_an_invalid_repository_is_rejected(client):
    assert (await mark(client, "not a repository")).status_code== 400
    assert (await listed(client, "not a repository")).status_code== 400


async def test_the_account_export_has_the_marks(client):
    created= (await mark(client)).json()
    await mark(client, **BIA)

    exported= (await client.get("/me/export", headers=headers())).json()["stride_false_positives"]
    assert [row["id"] for row in exported]== [created["id"]]


async def test_deleting_the_account_removes_the_marks(client, session, deleted_in_keycloak):
    await mark(client)
    await mark(client, **BIA)

    assert (await client.delete("/me", headers=headers())).status_code== 204
    assert await session.scalar(select(func.count()).select_from(StrideFalsePositive))== 1
