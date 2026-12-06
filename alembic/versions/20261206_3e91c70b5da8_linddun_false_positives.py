"""linddun false positives

Revision ID: 3e91c70b5da8
Revises: f6a8b0c2d4e5
Create Date: 2026-12-06 15:00:00.000000
"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str= "3e91c70b5da8"
down_revision: str | None= "f6a8b0c2d4e5"
branch_labels: str | Sequence[str] | None= None
depends_on: str | Sequence[str] | None= None


def upgrade() -> None:
    op.create_table("linddun_false_positives",
    sa.Column("user_id", sa.UUID(), nullable=False),
    sa.Column("repository", sa.String(), nullable=False),
    sa.Column("threat_id", sa.String(), nullable=False),
    sa.Column("component_id", sa.String(), nullable=False),
    sa.Column("component_name", sa.String(), nullable=True),
    sa.Column("file_path", sa.String(), nullable=True),
    sa.Column("source", sa.String(), nullable=True),
    sa.Column("target", sa.String(), nullable=True),
    sa.Column("reason", sa.Text(), nullable=True),
    sa.Column("threat", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_linddun_false_positives_user_id_users"), ondelete="CASCADE"),
    sa.PrimaryKeyConstraint("id", name=op.f("pk_linddun_false_positives"))
    )
    op.create_index(op.f("ix_linddun_false_positives_threat_id"), "linddun_false_positives", ["threat_id"], unique=False)
    op.create_index(op.f("ix_linddun_false_positives_user_id"), "linddun_false_positives", ["user_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_linddun_false_positives_user_id"), table_name="linddun_false_positives")
    op.drop_index(op.f("ix_linddun_false_positives_threat_id"), table_name="linddun_false_positives")
    op.drop_table("linddun_false_positives")
