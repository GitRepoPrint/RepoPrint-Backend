import uuid
from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints


class UserOut(BaseModel):
    model_config= ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    name: str | None
    role: str | None


class ProfileOut(UserOut):
    avatar_version: uuid.UUID | None= None


class ProfileIn(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60, pattern=r"^[^\x00-\x1f\x7f]+$")]


class AvatarOut(BaseModel):
    avatar_version: uuid.UUID
