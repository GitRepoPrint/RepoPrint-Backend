"""analysis stages

Revision ID: a7b9c1d3e5f6
Revises: f6a8b0c2d4e5
Create Date: 2026-12-06 12:00:00.000000
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str= "a7b9c1d3e5f6"
down_revision: str | None= "f6a8b0c2d4e5"
branch_labels: str | Sequence[str] | None= None
depends_on: str | Sequence[str] | None= None


def upgrade() -> None:
    op.create_table("analysis_stages",
    sa.Column("repository_id", sa.UUID(), nullable=False),
    sa.Column("stage", sa.String(), nullable=False),
    sa.Column("status", sa.String(), nullable=False),
    sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    sa.ForeignKeyConstraint(["repository_id"], ["repositories.id"], name=op.f("fk_analysis_stages_repository_id_repositories"), ondelete="CASCADE"),
    sa.PrimaryKeyConstraint("id", name=op.f("pk_analysis_stages")),
    sa.UniqueConstraint("repository_id", "stage", name=op.f("uq_analysis_stages_repository_id_stage"))
    )
    op.create_index(op.f("ix_analysis_stages_repository_id"), "analysis_stages", ["repository_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_analysis_stages_repository_id"), table_name="analysis_stages")
    op.drop_table("analysis_stages")
