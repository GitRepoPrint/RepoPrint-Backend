"""teams

Revision ID: e1c4a7d90b36
Revises: f2d5b8e0c347
Create Date: 2026-12-22 23:30:00.000000
"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str= "e1c4a7d90b36"
down_revision: str | None= "f2d5b8e0c347"
branch_labels: str | Sequence[str] | None= None
depends_on: str | Sequence[str] | None= None

FALSE_POSITIVES= ("stride_false_positives", "linddun_false_positives")


def id_column() -> sa.Column:
    return sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False)


def created_at() -> sa.Column:
    return sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False)


def flag(name: str) -> sa.Column:
    return sa.Column(name, sa.Boolean(), server_default=sa.text("false"), nullable=False)


def cascade(table: str, column: str, target: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint([column], [f"{target}.id"], name=op.f(f"fk_{table}_{column}_{target}"), ondelete="CASCADE")


def upgrade() -> None:
    op.create_table("team_repositories",
    id_column(),
    created_at(),
    sa.Column("team_id", sa.UUID(), nullable=False),
    sa.Column("repository_id", sa.UUID(), nullable=False),
    flag("share_history"),
    sa.Column("rights_confirmed_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("stopped_at", sa.DateTime(timezone=True), nullable=True),
    flag("transferred"),
    cascade("team_repositories", "team_id", "teams"),
    cascade("team_repositories", "repository_id", "repositories"),
    sa.PrimaryKeyConstraint("id", name=op.f("pk_team_repositories")),
    sa.UniqueConstraint("team_id", "repository_id", name=op.f("uq_team_repositories_team_id_repository_id")),
    )
    op.create_index(op.f("ix_team_repositories_team_id"), "team_repositories", ["team_id"])
    op.create_index(op.f("ix_team_repositories_repository_id"), "team_repositories", ["repository_id"])

    op.create_table("team_permissions",
    id_column(),
    sa.Column("team_repository_id", sa.UUID(), nullable=False),
    sa.Column("member_id", sa.UUID(), nullable=False),
    flag("git_stats"),
    flag("threats"),
    cascade("team_permissions", "team_repository_id", "team_repositories"),
    cascade("team_permissions", "member_id", "team_members"),
    sa.PrimaryKeyConstraint("id", name=op.f("pk_team_permissions")),
    sa.UniqueConstraint("team_repository_id", "member_id", name=op.f("uq_team_permissions_team_repository_id_member_id")),
    )
    op.create_index(op.f("ix_team_permissions_team_repository_id"), "team_permissions", ["team_repository_id"])
    op.create_index(op.f("ix_team_permissions_member_id"), "team_permissions", ["member_id"])

    op.create_table("team_invites",
    id_column(),
    created_at(),
    sa.Column("team_id", sa.UUID(), nullable=False),
    sa.Column("token_hash", sa.LargeBinary(), nullable=False),
    sa.Column("pin_hash", sa.LargeBinary(), nullable=False),
    sa.Column("grants", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column("failed_attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    cascade("team_invites", "team_id", "teams"),
    sa.PrimaryKeyConstraint("id", name=op.f("pk_team_invites")),
    sa.UniqueConstraint("token_hash", name=op.f("uq_team_invites_token_hash")),
    )
    op.create_index(op.f("ix_team_invites_team_id"), "team_invites", ["team_id"])

    op.create_table("team_transfers",
    id_column(),
    created_at(),
    sa.Column("team_id", sa.UUID(), nullable=False),
    sa.Column("member_id", sa.UUID(), nullable=False),
    flag("rights_confirmed"),
    cascade("team_transfers", "team_id", "teams"),
    cascade("team_transfers", "member_id", "team_members"),
    sa.PrimaryKeyConstraint("id", name=op.f("pk_team_transfers")),
    sa.UniqueConstraint("team_id", name=op.f("uq_team_transfers_team_id")),
    )
    op.create_index(op.f("ix_team_transfers_member_id"), "team_transfers", ["member_id"])

    for table in FALSE_POSITIVES:
        op.add_column(table, sa.Column("author_id", sa.UUID(), nullable=True))
        op.create_foreign_key(op.f(f"fk_{table}_author_id_users"), table, "users", ["author_id"], ["id"], ondelete="SET NULL")
        op.create_index(op.f(f"ix_{table}_author_id"), table, ["author_id"])
        rows= sa.table(table, sa.column("author_id", sa.UUID()), sa.column("user_id", sa.UUID()))
        op.execute(rows.update().values(author_id=rows.c.user_id))

    op.drop_index(op.f("ix_repositories_team_id"), table_name="repositories")
    op.drop_constraint(op.f("fk_repositories_team_id_teams"), "repositories", type_="foreignkey")
    op.drop_column("repositories", "team_id")


def downgrade() -> None:
    op.add_column("repositories", sa.Column("team_id", sa.UUID(), nullable=True))
    op.create_foreign_key(op.f("fk_repositories_team_id_teams"), "repositories", "teams", ["team_id"], ["id"], ondelete="CASCADE")
    op.create_index(op.f("ix_repositories_team_id"), "repositories", ["team_id"])
    for table in FALSE_POSITIVES:
        op.drop_index(op.f(f"ix_{table}_author_id"), table_name=table)
        op.drop_constraint(op.f(f"fk_{table}_author_id_users"), table, type_="foreignkey")
        op.drop_column(table, "author_id")
    for table in ("team_transfers", "team_invites", "team_permissions", "team_repositories"):
        op.drop_table(table)
