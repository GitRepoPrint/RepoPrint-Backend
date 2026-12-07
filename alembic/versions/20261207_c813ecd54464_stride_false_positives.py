"""stride false positives

Revision ID: c813ecd54464
Revises: d26f4b08e17c
Create Date: 2026-12-07 18:00:00.000000
"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str= "c813ecd54464"
down_revision: str | None= "d26f4b08e17c"
branch_labels: str | Sequence[str] | None= None
depends_on: str | Sequence[str] | None= None

UNIQUE= "uq_stride_false_positives_user_threat"


def upgrade() -> None:
    op.create_table("stride_false_positives",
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
    sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_stride_false_positives_user_id_users"), ondelete="CASCADE"),
    sa.PrimaryKeyConstraint("id", name=op.f("pk_stride_false_positives")),
    sa.UniqueConstraint("user_id", "repository", "threat_id", "component_id", name=op.f(UNIQUE))
    )
    op.create_index(op.f("ix_stride_false_positives_threat_id"), "stride_false_positives", ["threat_id"], unique=False)
    op.create_index(op.f("ix_stride_false_positives_user_id"), "stride_false_positives", ["user_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_stride_false_positives_user_id"), table_name="stride_false_positives")
    op.drop_index(op.f("ix_stride_false_positives_threat_id"), table_name="stride_false_positives")
    op.drop_table("stride_false_positives")
