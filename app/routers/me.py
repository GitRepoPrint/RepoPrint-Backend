from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pymongo.errors import PyMongoError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from app.routers.history import UNAVAILABLE, optional_history_store
from app.models import User
from app.schemas.user import AvatarOut, ProfileIn, ProfileOut
from app.services import account, audit, avatars
from app.services.auth import current_claims, get_current_user
from app.services.history.store import SnapshotStore
from app.services.keycloak_admin import KeycloakUnavailable

router= APIRouter(tags=["me"])


async def profile(session: AsyncSession, user: User) -> ProfileOut:
    return ProfileOut.model_validate(user).model_copy(update={"avatar_version": await avatars.version_of(session, user)})


@router.get("/me", response_model=ProfileOut)
async def me(user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
    return await profile(session, user)


@router.patch("/me", response_model=ProfileOut)
async def update_me(body: ProfileIn, user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
    user.name= body.name
    await session.commit()
    return await profile(session, user)


@router.get("/me/avatar")
async def avatar(user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
    image= await avatars.image_of(session, user)
    if image is None:
        raise HTTPException(404, "Sem foto")
    return Response(image, media_type="image/jpeg", headers={"Cache-Control": "private, no-cache", "X-Content-Type-Options": "nosniff"})


@router.put("/me/avatar", response_model=AvatarOut)
async def save_avatar(request: Request, user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
    image= bytearray()
    async for chunk in request.stream():
        image+= chunk
        if len(image) > avatars.MAX_BYTES:
            raise HTTPException(413, "A foto é demasiado grande")
    if not image.startswith(avatars.JPEG_START):
        raise HTTPException(415, "A foto tem de ser JPEG")
    return AvatarOut(avatar_version=await avatars.save(session, user, bytes(image)))


@router.delete("/me/avatar", status_code=204)
async def delete_avatar(user: User= Depends(get_current_user), session: AsyncSession= Depends(get_session)):
    await avatars.remove(session, user)
    return Response(status_code=204)


@router.get("/me/export")
async def export_me(
    user: User= Depends(get_current_user),
    session: AsyncSession= Depends(get_session),
    history_store: SnapshotStore | None= Depends(optional_history_store),
):
    try:
        data= await account.export_user_data(session, user, history_store)
    except PyMongoError:
        raise HTTPException(503, UNAVAILABLE)
    audit.record(session, "account.exported", user_id=user.id)
    await session.commit()
    return JSONResponse(
        jsonable_encoder(data),
        headers={"Content-Disposition": 'attachment; filename="repoprint-data.json"'},
    )


@router.delete("/me", status_code=204)
async def delete_me(
    claims: dict= Depends(current_claims),
    session: AsyncSession= Depends(get_session),
    history_store: SnapshotStore | None= Depends(optional_history_store),
):
    try:
        await account.delete_account(session, claims["sub"], history_store)
    except PyMongoError:
        raise HTTPException(503, "O histórico não pôde ser apagado e nada foi apagado. Tenta outra vez.")
    except KeycloakUnavailable:
        raise HTTPException(503, "Os dados foram apagados, mas a conta de login não. Tenta outra vez.")
    return Response(status_code=204)
