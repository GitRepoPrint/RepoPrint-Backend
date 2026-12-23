import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, LargeBinary, UniqueConstraint, false, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, CreatedAtMixin, IdMixin, foreign_key


class TeamRepository(IdMixin, CreatedAtMixin, Base):
    __tablename__= "team_repositories"
    __table_args__= (UniqueConstraint("team_id", "repository_id"),)

    team_id: Mapped[uuid.UUID]= foreign_key("teams.id")
    repository_id: Mapped[uuid.UUID]= foreign_key("repositories.id")
    share_history: Mapped[bool]= mapped_column(Boolean, server_default=false())
    rights_confirmed_at: Mapped[datetime | None]= mapped_column(DateTime(timezone=True))
    stopped_at: Mapped[datetime | None]= mapped_column(DateTime(timezone=True))
    transferred: Mapped[bool]= mapped_column(Boolean, server_default=false())


class TeamPermission(IdMixin, Base):
    __tablename__= "team_permissions"
    __table_args__= (UniqueConstraint("team_repository_id", "member_id"),)

    team_repository_id: Mapped[uuid.UUID]= foreign_key("team_repositories.id")
    member_id: Mapped[uuid.UUID]= foreign_key("team_members.id")
    git_stats: Mapped[bool]= mapped_column(Boolean, server_default=false())
    threats: Mapped[bool]= mapped_column(Boolean, server_default=false())


class TeamInvite(IdMixin, CreatedAtMixin, Base):
    __tablename__= "team_invites"

    team_id: Mapped[uuid.UUID]= foreign_key("teams.id")
    token_hash: Mapped[bytes]= mapped_column(LargeBinary, unique=True)
    pin_hash: Mapped[bytes]= mapped_column(LargeBinary)
    grants: Mapped[list]= mapped_column(JSONB)
    failed_attempts: Mapped[int]= mapped_column(Integer, server_default=text("0"))
    expires_at: Mapped[datetime]= mapped_column(DateTime(timezone=True))


class TeamTransfer(IdMixin, CreatedAtMixin, Base):
    __tablename__= "team_transfers"

    team_id: Mapped[uuid.UUID]= foreign_key("teams.id", unique=True)
    member_id: Mapped[uuid.UUID]= foreign_key("team_members.id")
    rights_confirmed: Mapped[bool]= mapped_column(Boolean, server_default=false())
