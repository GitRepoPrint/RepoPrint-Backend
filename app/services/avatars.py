import base64
import uuid

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import User, UserAvatar

MAX_BYTES= 256 * 1024
JPEG_START= b"\xff\xd8\xff"


async def version_of(session: AsyncSession, user: User) -> uuid.UUID | None:
    return await session.scalar(select(UserAvatar.id).where(UserAvatar.user_id == user.id))


async def image_of(session: AsyncSession, user: User) -> bytes | None:
    return await session.scalar(select(UserAvatar.image).where(UserAvatar.user_id == user.id))


async def base64_of(session: AsyncSession, user: User) -> str | None:
    image= await image_of(session, user)
    return base64.b64encode(image).decode() if image else None


async def save(session: AsyncSession, user: User, image: bytes) -> uuid.UUID:
    row= insert(UserAvatar).values(user_id=user.id, image=image)
    replaced= {"id": func.gen_random_uuid(), "image": image, "created_at": func.now()}
    version= await session.scalar(
        row.on_conflict_do_update(index_elements=["user_id"], set_=replaced).returning(UserAvatar.id)
    )
    await session.commit()
    return version


async def remove(session: AsyncSession, user: User) -> None:
    await session.execute(delete(UserAvatar).where(UserAvatar.user_id == user.id))
    await session.commit()
