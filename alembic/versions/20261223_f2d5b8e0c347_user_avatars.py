"""user avatars

Revision ID: f2d5b8e0c347
Revises: c813ecd54464
Create Date: 2026-12-23 12:00:00.000000
"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str= "f2d5b8e0c347"
down_revision: str | None= "c813ecd54464"
branch_labels: str | Sequence[str] | None= None
depends_on: str | Sequence[str] | None= None


def upgrade() -> None:
    op.create_table("user_avatars",
    sa.Column("user_id", sa.UUID(), nullable=False),
    sa.Column("image", sa.LargeBinary(), nullable=False),
    sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_user_avatars_user_id_users"), ondelete="CASCADE"),
    sa.PrimaryKeyConstraint("id", name=op.f("pk_user_avatars")),
    sa.UniqueConstraint("user_id", name=op.f("uq_user_avatars_user_id"))
    )


def downgrade() -> None:
    op.drop_table("user_avatars")
