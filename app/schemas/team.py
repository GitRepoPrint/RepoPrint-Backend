import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

from app.schemas.history import SnapshotDetailOut, SnapshotOut

TeamName= Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
InviteToken= Annotated[str, StringConstraints(min_length=20, max_length=100)]
Pin= Annotated[str, StringConstraints(pattern=r"^\d{6}$")]


class TeamIn(BaseModel):
    name: TeamName


class Grant(BaseModel):
    repository_id: uuid.UUID
    git_stats: bool= False
    threats: bool= False


class MemberGrant(BaseModel):
    member_id: uuid.UUID
    git_stats: bool= False
    threats: bool= False


class ShareRepositoryIn(BaseModel):
    repository_id: uuid.UUID
    confirmed: bool= False
    share_history: bool= False
    permissions: list[MemberGrant]= Field(default_factory=list, max_length=500)


class SharingIn(BaseModel):
    share_history: bool


class GrantsIn(BaseModel):
    permissions: list[Grant]= Field(max_length=500)


class InviteTokenIn(BaseModel):
    token: InviteToken


class AcceptInviteIn(InviteTokenIn):
    pin: Pin


class TransferIn(BaseModel):
    member_id: uuid.UUID
    confirmed: bool= False


class MemberOut(BaseModel):
    id: uuid.UUID
    name: str | None


class TeamRepositoryOut(BaseModel):
    id: uuid.UUID
    name: str
    is_private: bool
    share_history: bool
    stopped: bool
    permissions: list[MemberGrant]


class InviteOut(BaseModel):
    id: uuid.UUID
    expires_at: datetime


class CreatedInviteOut(InviteOut):
    token: str
    pin: str


class InvitePreviewOut(BaseModel):
    team: str
    expires_at: datetime


class OwnedTeamOut(BaseModel):
    id: uuid.UUID
    name: str
    members: list[MemberOut]
    repositories: list[TeamRepositoryOut]
    invites: list[InviteOut]
    transfer_to: uuid.UUID | None


class MembershipOut(BaseModel):
    id: uuid.UUID
    name: str


class TransferOfferOut(MembershipOut):
    repositories: int


class TeamsOut(BaseModel):
    owned: list[OwnedTeamOut]
    memberships: list[MembershipOut]
    offers: list[TransferOfferOut]
    saves_analyses: bool


class SharedPermissionsOut(BaseModel):
    git_stats: bool
    threats: bool


class SharedRepositoryOut(BaseModel):
    id: uuid.UUID
    name: str
    is_private: bool
    teams: list[str]
    permissions: SharedPermissionsOut
    history: bool


class SharedAnalysisOut(SharedRepositoryOut):
    snapshot: SnapshotDetailOut | None


class SharedHistoryOut(SharedRepositoryOut):
    snapshots: list[SnapshotOut]


MarkedBy= Literal["you", "member", "former_member", "hidden"]


class FalsePositiveOut(BaseModel):
    id: uuid.UUID
    threat_id: str
    component_id: str
    reason: str | None
    marked_by: MarkedBy
    author: str | None
    can_undo: bool
