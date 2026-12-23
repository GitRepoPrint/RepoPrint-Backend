import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import SecretStr
from sqlalchemy import func, select, update

from app.config import settings
from app.linddun.models import LinddunFalsePositive
from app.models import AnalysisStage, AuditLog, Repository, TeamInvite, TeamMember, TeamRepository, User
from app.routers.history import get_history_service, optional_history_store
from app.routers.teams import optional_history_service
from app.services import teams
from app.services.history.crypto import Keyring
from app.services.history.service import HistoryService
from app.services.history.store import InMemorySnapshotStore
from app.stride.models import StrideFalsePositive
from main import app

from test_account import deleted_in_keycloak
from test_auth import bearer, client, keycloak, make_token
from test_github_oauth import connect_as, github_app, hub
from test_history_service import activity, dfd

pytestmark= pytest.mark.anyio

ANA= {}
BIA= {"sub": "sub-2", "email": "bia@example.com", "preferred_username": "bia"}
RUI= {"sub": "sub-3", "email": "rui@example.com", "preferred_username": "rui"}
THREAT= {"threat_id": "STRIDE-S-01", "component_id": "process:app/auth", "component_name": "app/auth", "category": "Spoofing", "evidence": []}
STRIDE= "/stride/false-positives"


@pytest.fixture(autouse=True)
def fresh_limits():
    app.state.invite_limiter= None
    teams._access_checked.clear()
    yield
    app.state.invite_limiter= None


class World:
    def __init__(self, client, session, hub):
        self.client, self.session, self.hub= client, session, hub
        self.store= InMemorySnapshotStore()
        self.service= HistoryService(
            self.store, Keyring({"k1": os.urandom(32)}, "k1"), retention_days=365, max_per_repo=50, max_payload_bytes=1_000_000, min_interval=timedelta(0)
        )

    async def call(self, method, path, who=ANA, **kwargs):
        return await self.client.request(method, path, headers=bearer(make_token(**who)), **kwargs)

    async def ok(self, method, path, who=ANA, **kwargs):
        response= await self.call(method, path, who, **kwargs)
        assert response.status_code < 300, (method, path, response.status_code, response.text)
        return response.json() if response.content else None

    async def user(self, who=ANA) -> User:
        await self.ok("GET", "/me", who)
        return await self.session.scalar(select(User).where(User.keycloak_sub== who.get("sub", "sub-1")))

    async def connect(self, code="code-ana", who=ANA):
        response= await connect_as(self.client, self.hub, code, **who)
        assert response.status_code < 300, response.text

    async def repository(self, who=ANA, name="o/r", private=False) -> str:
        user= await self.user(who)
        repository= Repository(user_id=user.id, url=f"https://github.com/{name}", provider="github", name=name, is_private=private, default_branch="main")
        self.session.add(repository)
        await self.session.commit()
        return str(repository.id)

    async def record(self, repository_id, who=ANA, **payloads):
        user= await self.user(who)
        record, _= await self.service.record(str(user.id), repository_id, "o/r", payloads or {"git": activity(), "dfd": dfd()})
        return record

    async def team(self, name="Equipa A", repository_id=None, who=ANA, **sharing) -> str:
        team_id= (await self.ok("POST", "/teams", who, json={"name": name}))["id"]
        if repository_id:
            await self.ok("POST", f"/teams/{team_id}/repositories", who, json={"repository_id": repository_id, **sharing})
        return team_id

    async def join(self, team_id, who=BIA, owner=ANA, permissions=()):
        invite= await self.ok("POST", f"/teams/{team_id}/invites", owner, json={"permissions": list(permissions)})
        await self.ok("POST", "/team-invites/accept", who, json={"token": invite["token"], "pin": invite["pin"]})
        user= await self.user(who)
        return str(await self.session.scalar(select(TeamMember.id).where(TeamMember.team_id== uuid.UUID(team_id), TeamMember.user_id== user.id)))


@pytest.fixture
async def world(client, session, hub):
    state= World(client, session, hub)
    app.dependency_overrides[get_history_service]= lambda: state.service
    app.dependency_overrides[optional_history_service]= lambda: state.service
    app.dependency_overrides[optional_history_store]= lambda: state.store
    return state


def grant(repository_id, git_stats=False, threats=False):
    return {"repository_id": repository_id, "git_stats": git_stats, "threats": threats}


async def test_every_team_route_needs_a_session(client):
    some= uuid.uuid4()
    for method, path in [
        ("GET", "/teams"), ("POST", "/teams"), ("PATCH", f"/teams/{some}"), ("DELETE", f"/teams/{some}"), ("POST", f"/teams/{some}/repositories"),
        ("PATCH", f"/teams/{some}/repositories/{some}"), ("DELETE", f"/teams/{some}/repositories/{some}"), ("PUT", f"/teams/{some}/members/{some}/permissions"),
        ("DELETE", f"/teams/{some}/members/{some}"), ("DELETE", f"/teams/{some}/membership"), ("POST", f"/teams/{some}/invites"),
        ("DELETE", f"/teams/{some}/invites/{some}"), ("POST", "/team-invites/preview"), ("POST", "/team-invites/accept"), ("POST", f"/teams/{some}/transfer"),
        ("DELETE", f"/teams/{some}/transfer"), ("POST", f"/teams/{some}/transfer/accept"), ("GET", "/shared/repositories"), ("GET", f"/shared/repositories/{some}"),
        ("GET", f"/shared/repositories/{some}/history"), ("GET", f"/shared/repositories/{some}/history/{some}"),
    ]:
        assert (await client.request(method, path)).status_code== 401, (method, path)


async def test_only_the_owner_manages_a_team(world):
    repository_id= await world.repository()
    team_id= await world.team(repository_id=repository_id)
    member_id= await world.join(team_id)
    invite= await world.ok("POST", f"/teams/{team_id}/invites", json={"permissions": []})

    for who in (BIA, RUI):
        for method, path, body in [
            ("PATCH", f"/teams/{team_id}", {"name": "x"}), ("DELETE", f"/teams/{team_id}", None),
            ("POST", f"/teams/{team_id}/repositories", {"repository_id": repository_id}),
            ("PATCH", f"/teams/{team_id}/repositories/{repository_id}", {"share_history": True}), ("DELETE", f"/teams/{team_id}/repositories/{repository_id}", None),
            ("PUT", f"/teams/{team_id}/members/{member_id}/permissions", {"permissions": [grant(repository_id, True, True)]}),
            ("DELETE", f"/teams/{team_id}/members/{member_id}", None), ("POST", f"/teams/{team_id}/invites", {"permissions": []}),
            ("DELETE", f"/teams/{team_id}/invites/{invite['id']}", None), ("POST", f"/teams/{team_id}/transfer", {"member_id": member_id}),
        ]:
            assert (await world.call(method, path, who, json=body)).status_code== 404, (method, path)
    assert (await world.ok("GET", "/shared/repositories", BIA))[0]["permissions"]== {"git_stats": False, "threats": False}


async def test_a_member_sees_only_the_name_of_the_team(world):
    team_id= await world.team(repository_id=await world.repository())
    await world.join(team_id)

    listed= await world.ok("GET", "/teams", BIA)
    assert (listed["owned"], listed["memberships"], listed["offers"])== ([], [{"id": team_id, "name": "Equipa A"}], [])
    owned= (await world.ok("GET", "/teams"))["owned"][0]
    assert [member["name"] for member in owned["members"]]== ["bia"]
    assert "@" not in str(owned)


async def test_a_team_name_cannot_be_blank_or_huge(world):
    for name in ("   ", "", "a" * 61):
        assert (await world.call("POST", "/teams", json={"name": name})).status_code== 422


async def test_an_invite_works_once_and_gives_what_was_chosen(world):
    repository_id= await world.repository()
    team_id= await world.team(repository_id=repository_id)
    invite= await world.ok("POST", f"/teams/{team_id}/invites", json={"permissions": [grant(repository_id, git_stats=True)]})
    body= {"token": invite["token"], "pin": invite["pin"]}

    assert (await world.ok("POST", "/team-invites/preview", BIA, json={"token": invite["token"]}))["team"]== "Equipa A"
    await world.ok("POST", "/team-invites/accept", BIA, json=body)

    assert (await world.call("POST", "/team-invites/accept", RUI, json=body)).status_code== 404
    assert (await world.ok("GET", "/shared/repositories", BIA))[0]["permissions"]== {"git_stats": True, "threats": False}


async def test_the_database_never_has_the_token_or_the_pin(world, session):
    team_id= await world.team()
    invite= await world.ok("POST", f"/teams/{team_id}/invites", json={"permissions": []})

    row= await session.scalar(select(TeamInvite))
    assert invite["token"].encode() not in row.token_hash and invite["pin"].encode() not in row.pin_hash
    assert row.expires_at - datetime.now(timezone.utc) <= timedelta(hours=1)
    exported= (await world.call("GET", "/me/export")).text
    assert "token_hash" not in exported and "pin_hash" not in exported


async def test_three_wrong_pins_kill_the_invite(world):
    team_id= await world.team()
    invite= await world.ok("POST", f"/teams/{team_id}/invites", json={"permissions": []})
    wrong= "000000" if invite["pin"] != "000000" else "111111"

    answers= [await world.call("POST", "/team-invites/accept", BIA, json={"token": invite["token"], "pin": wrong}) for _ in range(3)]

    assert [answer.status_code for answer in answers]== [403, 403, 404]
    assert [answer.json()["detail"].get("attempts_left") for answer in answers]== [2, 1, None]
    assert (await world.call("POST", "/team-invites/accept", BIA, json={"token": invite["token"], "pin": invite["pin"]})).status_code== 404


async def test_an_expired_or_cancelled_invite_does_not_work(world, session):
    team_id= await world.team()
    first= await world.ok("POST", f"/teams/{team_id}/invites", json={"permissions": []})
    await world.ok("DELETE", f"/teams/{team_id}/invites/{first['id']}")
    second= await world.ok("POST", f"/teams/{team_id}/invites", json={"permissions": []})
    await session.execute(update(TeamInvite).values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)))
    await session.commit()

    for invite in (first, second):
        assert (await world.call("POST", "/team-invites/accept", BIA, json={"token": invite["token"], "pin": invite["pin"]})).status_code== 404
    assert (await world.ok("GET", "/teams"))["owned"][0]["invites"]== []


async def test_owner_and_members_cannot_use_an_invite(world):
    team_id= await world.team()
    await world.join(team_id)
    invite= await world.ok("POST", f"/teams/{team_id}/invites", json={"permissions": []})
    body= {"token": invite["token"], "pin": invite["pin"]}

    assert (await world.call("POST", "/team-invites/accept", json=body)).json()["detail"]["code"]== "own_team"
    assert (await world.call("POST", "/team-invites/accept", BIA, json=body)).json()["detail"]["code"]== "already_member"
    await world.ok("POST", "/team-invites/accept", RUI, json=body)


async def test_a_private_repository_needs_the_confirmation_and_records_it(world, session):
    await world.connect()
    world.hub.repos.private= True
    repository_id= await world.repository(private=False)
    team_id= await world.team()
    path= f"/teams/{team_id}/repositories"

    refused= await world.call("POST", path, json={"repository_id": repository_id})
    assert refused.status_code== 422 and refused.json()["detail"]["code"]== "confirmation_required"
    await world.ok("POST", path, json={"repository_id": repository_id, "confirmed": True})

    assert (await session.scalar(select(TeamRepository.rights_confirmed_at))) is not None
    details= await session.scalar(select(AuditLog.details).where(AuditLog.action== "team.repository_shared"))
    assert details["private"] is True and details["rights_confirmed"] is True


async def test_only_own_repositories_can_be_shared(world):
    theirs= await world.repository(BIA)
    team_id= await world.team()

    assert (await world.call("POST", f"/teams/{team_id}/repositories", json={"repository_id": theirs})).status_code== 404


async def test_each_permission_opens_only_its_part(world):
    repository_id= await world.repository()
    await world.record(repository_id)
    team_id= await world.team(repository_id=repository_id)
    member_id= await world.join(team_id)
    path= f"/shared/repositories/{repository_id}"

    assert (await world.call("GET", path, BIA)).status_code== 404
    for wanted, part in ((grant(repository_id, git_stats=True), "git"), (grant(repository_id, threats=True), "dfd")):
        await world.ok("PUT", f"/teams/{team_id}/members/{member_id}/permissions", json={"permissions": [wanted]})
        body= await world.ok("GET", path, BIA)
        assert set(body["snapshot"]["payload"])== {part}
        assert set(body["snapshot"]["summary"])== {"parts", part} and body["snapshot"]["summary"]["parts"]== [part]
        assert (await world.call("GET", STRIDE, BIA, params={"repository": "o/r", "shared": repository_id})).status_code== (200 if part== "dfd" else 404)
    assert (await world.call("GET", path, RUI)).status_code== 404


async def test_a_member_cannot_use_the_owners_routes(world):
    repository_id= await world.repository()
    record= await world.record(repository_id)
    team_id= await world.team(repository_id=repository_id, share_history=True)
    await world.join(team_id, permissions=[grant(repository_id, True, True)])

    base= f"/repositories/{repository_id}"
    for method, path in [("GET", f"{base}/history/snapshots"), ("POST", f"{base}/history/snapshots"), ("DELETE", f"{base}/history/snapshots/{record.id}"), ("DELETE", base)]:
        assert (await world.call(method, path, BIA, json={} if method== "POST" else None)).status_code== 404
    assert await world.ok("GET", "/repositories", BIA)== []


async def test_without_an_analysis_the_member_gets_an_empty_answer(world):
    repository_id= await world.repository()
    team_id= await world.team(repository_id=repository_id)
    await world.join(team_id, permissions=[grant(repository_id, True, True)])

    assert (await world.ok("GET", f"/shared/repositories/{repository_id}", BIA))["snapshot"] is None


async def test_permissions_of_several_teams_add_up_but_history_does_not_leak(world):
    repository_id= await world.repository()
    record= await world.record(repository_id)
    with_history= await world.team("A", repository_id, share_history=True)
    without= await world.team("B", repository_id)
    await world.join(with_history, permissions=[grant(repository_id, git_stats=True)])
    await world.join(without, permissions=[grant(repository_id, threats=True)])

    [shared]= await world.ok("GET", "/shared/repositories", BIA)
    assert shared["teams"]== ["A", "B"] and shared["permissions"]== {"git_stats": True, "threats": True}
    history= await world.ok("GET", f"/shared/repositories/{repository_id}/history", BIA)
    assert history["snapshots"][0]["summary"]["parts"]== ["git"]
    old= await world.ok("GET", f"/shared/repositories/{repository_id}/history/{record.id}", BIA)
    assert set(old["snapshot"]["payload"])== {"git"} and old["permissions"]== {"git_stats": True, "threats": False}


async def test_history_is_closed_until_the_owner_shares_it(world):
    repository_id= await world.repository()
    record= await world.record(repository_id)
    team_id= await world.team(repository_id=repository_id)
    await world.join(team_id, permissions=[grant(repository_id, True, True)])
    path= f"/shared/repositories/{repository_id}/history"

    assert [(await world.call("GET", url, BIA)).status_code for url in (path, f"{path}/{record.id}")]== [404, 404]
    await world.ok("PATCH", f"/teams/{team_id}/repositories/{repository_id}", json={"share_history": True})
    assert [(await world.call("GET", url, BIA)).status_code for url in (path, f"{path}/{record.id}")]== [200, 200]


async def test_sharing_stops_when_github_refuses_the_owner(world):
    await world.connect()
    repository_id= await world.repository()
    await world.record(repository_id)
    team_id= await world.team(repository_id=repository_id)
    await world.join(team_id, permissions=[grant(repository_id, True, True)])
    path= f"/shared/repositories/{repository_id}"
    await world.ok("GET", path, BIA)

    world.hub.repos.missing= True
    teams._access_checked.clear()
    assert (await world.call("GET", path, BIA)).status_code== 404
    assert await world.ok("GET", "/shared/repositories", BIA)== []
    assert (await world.ok("GET", "/teams"))["owned"][0]["repositories"][0]["stopped"] is True
    assert (await world.call("POST", f"/teams/{team_id}/repositories", json={"repository_id": repository_id})).json()["detail"]["code"]== "no_github_access"

    world.hub.repos.missing= False
    await world.ok("POST", f"/teams/{team_id}/repositories", json={"repository_id": repository_id})
    assert (await world.ok("GET", path, BIA))["permissions"]== {"git_stats": True, "threats": True}


async def test_disconnecting_github_or_an_outage_keeps_the_last_analysis(world):
    await world.connect()
    repository_id= await world.repository()
    await world.record(repository_id)
    team_id= await world.team(repository_id=repository_id)
    await world.join(team_id, permissions=[grant(repository_id, True, True)])

    world.hub.repos.limited= True
    await world.ok("GET", f"/shared/repositories/{repository_id}", BIA)
    world.hub.repos.limited= False
    await world.ok("DELETE", "/github/connection")
    world.hub.repos.missing= True
    await world.ok("GET", f"/shared/repositories/{repository_id}", BIA)


@pytest.mark.parametrize("url, model", [(STRIDE, StrideFalsePositive), ("/linddun/false-positives", LinddunFalsePositive)])
async def test_false_positives_are_shared_and_only_the_owner_sees_who_marked(world, session, url, model):
    repository_id= await world.repository()
    team_id= await world.team(repository_id=repository_id)
    everything= [grant(repository_id, True, True)]
    bia= await world.join(team_id, permissions=everything)
    await world.join(team_id, RUI, permissions=everything)
    threat= THREAT if model is StrideFalsePositive else {**THREAT, "threat_id": "L1", "category": "Linking"}
    body= {"repository": "o/r", "threat": threat, "reason": "é interno", "shared": repository_id}

    marked= await world.ok("POST", url, BIA, json=body)
    assert (marked["marked_by"], marked["author"], marked["can_undo"])== ("you", None, True)
    [seen]= await world.ok("GET", url, RUI, params={"repository": "o/r", "shared": repository_id})
    assert (seen["reason"], seen["marked_by"], seen["author"], seen["can_undo"])== ("é interno", "hidden", None, False)
    [owner]= await world.ok("GET", url, params={"repository": "o/r"})
    assert (owner["marked_by"], owner["author"], owner["can_undo"])== ("member", "bia", True)
    assert await world.ok("GET", url, BIA, params={"repository": "o/r"})== []

    assert (await world.ok("POST", url, RUI, json={**body, "reason": "outro"}))["reason"]== "é interno"
    assert (await world.call("DELETE", f"{url}/{marked['id']}", RUI)).status_code== 404
    await world.ok("DELETE", f"/teams/{team_id}/members/{bia}")
    assert (await world.call("DELETE", f"{url}/{marked['id']}", BIA)).status_code== 404
    [owner]= await world.ok("GET", url, params={"repository": "o/r"})
    assert (owner["marked_by"], owner["author"], owner["reason"])== ("former_member", None, "é interno")
    await world.ok("DELETE", f"{url}/{marked['id']}")
    assert await session.scalar(select(func.count()).select_from(model))== 0


async def test_leaving_a_team_ends_the_access(world, session):
    repository_id= await world.repository()
    team_id= await world.team(repository_id=repository_id)
    await world.join(team_id, permissions=[grant(repository_id, True, True)])

    await world.ok("DELETE", f"/teams/{team_id}/membership", BIA)

    assert await world.ok("GET", "/shared/repositories", BIA)== []
    assert (await world.call("DELETE", f"/teams/{team_id}/membership", BIA)).status_code== 404


async def test_deleting_a_team_keeps_the_repository_and_its_history(world, session):
    repository_id= await world.repository()
    await world.record(repository_id)
    team_id= await world.team(repository_id=repository_id)
    await world.join(team_id, permissions=[grant(repository_id, True, True)])

    await world.ok("DELETE", f"/teams/{team_id}")

    assert [item["id"] for item in await world.ok("GET", "/repositories")]== [repository_id]
    assert len(await world.ok("GET", f"/repositories/{repository_id}/history/snapshots"))== 1
    assert await world.ok("GET", "/shared/repositories", BIA)== []


async def test_deleting_the_members_account_keeps_the_mark_without_a_name(world, session, deleted_in_keycloak):
    repository_id= await world.repository()
    team_id= await world.team(repository_id=repository_id)
    await world.join(team_id, permissions=[grant(repository_id, threats=True)])
    await world.ok("POST", STRIDE, BIA, json={"repository": "o/r", "threat": THREAT, "reason": "x", "shared": repository_id})
    assert len((await world.ok("GET", "/me/export", BIA))["stride_false_positives"])== 1

    await world.ok("DELETE", "/me", BIA)
    session.expire_all()

    assert (await world.ok("GET", STRIDE, params={"repository": "o/r"}))[0]["marked_by"]== "former_member"


async def test_deleting_the_owners_account_deletes_the_team(world, session, deleted_in_keycloak):
    repository_id= await world.repository()
    team_id= await world.team(repository_id=repository_id)
    await world.join(team_id, permissions=[grant(repository_id, True, True)])

    await world.ok("DELETE", "/me")
    session.expire_all()

    assert (await world.ok("GET", "/teams", BIA))["memberships"]== []
    assert await world.ok("GET", "/shared/repositories", BIA)== []


async def test_a_transfer_copies_everything_and_needs_the_new_owner_to_accept(world, session):
    repository_id= await world.repository()
    ana= await world.user()
    session.add(AnalysisStage(repository_id=uuid.UUID(repository_id), stage="git", status="completed", started_at=datetime.now(timezone.utc)))
    await session.commit()
    record= await world.record(repository_id)
    team_id= await world.team(repository_id=repository_id, share_history=True)
    everything= [grant(repository_id, True, True)]
    bia_member= await world.join(team_id, permissions=everything)
    await world.join(team_id, RUI, permissions=everything)
    await world.ok("POST", STRIDE, RUI, json={"repository": "o/r", "threat": THREAT, "reason": "do rui", "shared": repository_id})
    await world.ok("POST", STRIDE, json={"repository": "o/r", "threat": {**THREAT, "component_id": "outro"}, "reason": "da ana"})

    assert (await world.call("POST", f"/teams/{team_id}/transfer/accept", BIA)).status_code== 404
    await world.ok("POST", f"/teams/{team_id}/transfer", json={"member_id": bia_member})
    assert (await world.ok("GET", "/teams", BIA))["offers"]== [{"id": team_id, "name": "Equipa A", "repositories": 1}]
    assert (await world.call("POST", f"/teams/{team_id}/transfer/accept", RUI)).status_code== 404
    await world.ok("POST", f"/teams/{team_id}/transfer/accept", BIA)
    session.expire_all()

    [copy]= await world.ok("GET", "/repositories", BIA)
    assert copy["id"] != repository_id and copy["analysis"]["stages"]["git"]== "completed"
    [snapshot]= await world.ok("GET", f"/repositories/{copy['id']}/history/snapshots", BIA)
    opened= await world.ok("GET", f"/repositories/{copy['id']}/history/snapshots/{snapshot['id']}", BIA)
    assert set(opened["payload"])== {"git", "dfd"} and snapshot["id"] != record.id
    marks= {item["reason"]: item for item in await world.ok("GET", STRIDE, BIA, params={"repository": "o/r"})}
    assert {reason: item["author"] for reason, item in marks.items()}== {"do rui": "rui", "da ana": "ana"}

    assert [item["id"] for item in await world.ok("GET", "/repositories")]== [repository_id]
    assert len(await world.ok("GET", f"/repositories/{repository_id}/history/snapshots"))== 1
    assert {item["reason"]: item["marked_by"] for item in await world.ok("GET", STRIDE, params={"repository": "o/r"})}== {"do rui": "former_member", "da ana": "you"}
    assert await world.ok("GET", "/shared/repositories")== [{
        "id": copy["id"], "name": "o/r", "is_private": False, "teams": ["Equipa A"], "permissions": {"git_stats": False, "threats": False}, "history": False,
    }]
    assert (await world.ok("GET", f"/shared/repositories/{copy['id']}", RUI))["snapshot"] is not None
    logs= await session.scalars(select(AuditLog.user_id).where(AuditLog.action== "team.created"))
    assert list(logs)== [ana.id]


async def test_a_transfer_to_someone_who_has_the_repository_joins_both(world, session):
    repository_id= await world.repository()
    await world.record(repository_id)
    own= await world.repository(BIA)
    await world.ok("POST", STRIDE, BIA, json={"repository": "o/r", "threat": THREAT, "reason": "da bia"})
    await world.ok("POST", STRIDE, json={"repository": "o/r", "threat": THREAT, "reason": "da ana"})
    team_id= await world.team(repository_id=repository_id)
    member_id= await world.join(team_id)

    await world.ok("POST", f"/teams/{team_id}/transfer", json={"member_id": member_id})
    await world.ok("POST", f"/teams/{team_id}/transfer/accept", BIA)

    assert [item["id"] for item in await world.ok("GET", "/repositories", BIA)]== [own]
    assert [item["reason"] for item in await world.ok("GET", STRIDE, BIA, params={"repository": "o/r"})]== ["da bia"]
    assert len(await world.ok("GET", f"/repositories/{own}/history/snapshots", BIA))== 1


async def test_a_private_transfer_needs_the_confirmation_and_can_be_declined(world):
    await world.connect()
    world.hub.repos.private= True
    repository_id= await world.repository(private=True)
    team_id= await world.team(repository_id=repository_id, confirmed=True)
    member_id= await world.join(team_id)
    path= f"/teams/{team_id}/transfer"

    assert (await world.call("POST", path, json={"member_id": member_id})).json()["detail"]["code"]== "confirmation_required"
    await world.ok("POST", path, json={"member_id": member_id, "confirmed": True})
    assert (await world.call("DELETE", path, RUI)).status_code== 404
    await world.ok("DELETE", path, BIA)
    assert (await world.call("POST", f"{path}/accept", BIA)).status_code== 404


async def test_after_a_transfer_the_new_owner_needs_no_github_access(world):
    repository_id= await world.repository()
    await world.record(repository_id)
    team_id= await world.team(repository_id=repository_id)
    member_id= await world.join(team_id)
    await world.join(team_id, RUI, permissions=[grant(repository_id, True, True)])
    await world.connect("code-bia", BIA)
    await world.ok("POST", f"/teams/{team_id}/transfer", json={"member_id": member_id})
    await world.ok("POST", f"/teams/{team_id}/transfer/accept", BIA)

    world.hub.repos.missing= True
    [shared]= await world.ok("GET", "/shared/repositories", RUI)
    assert (await world.ok("GET", f"/shared/repositories/{shared['id']}", RUI))["snapshot"] is not None


async def test_a_failed_transfer_leaves_nothing_behind(world, session, monkeypatch):
    repository_id= await world.repository()
    await world.record(repository_id)
    team_id= await world.team(repository_id=repository_id)
    member_id= await world.join(team_id)
    await world.ok("POST", f"/teams/{team_id}/transfer", json={"member_id": member_id})

    async def broken(*args):
        raise teams.TeamError(500, "falhou")

    monkeypatch.setattr(teams, "forget_former_authors", broken)
    assert (await world.call("POST", f"/teams/{team_id}/transfer/accept", BIA)).status_code== 500

    assert await world.ok("GET", "/repositories", BIA)== []
    assert len(world.store._records)== 1
    assert (await world.ok("GET", "/teams"))["owned"][0]["transfer_to"]== member_id


@pytest.mark.parametrize("keys, active, saves", [("k1:abc", "k1", True), (None, None, False)])
async def test_the_team_list_says_whether_analyses_are_being_saved(world, monkeypatch, keys, active, saves):
    monkeypatch.setattr(settings, "mongo_url", "mongodb://localhost")
    monkeypatch.setattr(settings, "history_master_keys", SecretStr(keys) if keys else None)
    monkeypatch.setattr(settings, "history_active_key_id", active)

    assert (await world.ok("GET", "/teams", ANA))["saves_analyses"] is saves
