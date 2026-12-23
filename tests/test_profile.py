import base64

import pytest
from sqlalchemy import func, select

from app.models import UserAvatar
from app.services import avatars

from test_auth import bearer, client, keycloak, make_token

pytestmark= pytest.mark.anyio

PHOTO= b"\xff\xd8\xff\xe0" + b"a" * 100
OTHER_PHOTO= b"\xff\xd8\xff\xe0" + b"b" * 100


def ana():
    return bearer(make_token())


async def test_the_chosen_name_survives_the_next_sign_in(client):
    response= await client.patch("/me", headers=ana(), json={"name": "  Ana Sousa  "})
    later= await client.get("/me", headers=bearer(make_token(name="Nome do Keycloak")))

    assert response.status_code== 200
    assert response.json()["name"]== later.json()["name"]== "Ana Sousa"


@pytest.mark.parametrize("name", ["", "   ", "a" * 61, "ana\nsousa", None])
async def test_a_name_that_cannot_be_shown_is_refused(client, name):
    assert (await client.patch("/me", headers=ana(), json={"name": name})).status_code== 422


async def test_a_photo_can_be_added_replaced_and_removed(client, session):
    assert (await client.get("/me", headers=ana())).json()["avatar_version"] is None
    assert (await client.get("/me/avatar", headers=ana())).status_code== 404

    first= await client.put("/me/avatar", headers=ana(), content=PHOTO)
    second= await client.put("/me/avatar", headers=ana(), content=OTHER_PHOTO)
    image= await client.get("/me/avatar", headers=ana())
    current= (await client.get("/me", headers=ana())).json()["avatar_version"]

    assert first.json()["avatar_version"] != second.json()["avatar_version"]== current
    assert image.content== OTHER_PHOTO and image.headers["content-type"]== "image/jpeg"
    assert "private" in image.headers["cache-control"]
    assert await session.scalar(select(func.count()).select_from(UserAvatar))== 1

    assert (await client.delete("/me/avatar", headers=ana())).status_code== 204
    assert (await client.get("/me/avatar", headers=ana())).status_code== 404


async def test_only_small_jpeg_photos_are_accepted(client):
    svg= await client.put("/me/avatar", headers=ana(), content=b"<svg onload=alert(1)>")
    big= await client.put("/me/avatar", headers=ana(), content=PHOTO + b"a" * avatars.MAX_BYTES)

    assert (svg.status_code, big.status_code)== (415, 413)


async def test_nobody_sees_the_photo_of_another_account(client):
    await client.put("/me/avatar", headers=ana(), content=PHOTO)

    bia= bearer(make_token(sub="sub-2", email="bia@example.com"))

    assert (await client.get("/me/avatar", headers=bia)).status_code== 404


async def test_the_photo_goes_in_the_export(client):
    await client.put("/me/avatar", headers=ana(), content=PHOTO)

    body= (await client.get("/me/export", headers=ana())).json()

    assert base64.b64decode(body["photo_jpeg_base64"])== PHOTO


@pytest.mark.parametrize("method, path", [("PATCH", "/me"), ("GET", "/me/avatar"), ("PUT", "/me/avatar"), ("DELETE", "/me/avatar")])
async def test_the_profile_needs_a_token(client, method, path):
    assert (await client.request(method, path)).status_code== 401
