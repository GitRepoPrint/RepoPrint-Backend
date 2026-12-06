"""linddun false positives by user

Revision ID: d26f4b08e17c
Revises: 3e91c70b5da8
Create Date: 2026-12-06 16:00:00.000000
"""
from collections.abc import Sequence

from alembic import op

revision: str= "d26f4b08e17c"
down_revision: str | None= "3e91c70b5da8"
branch_labels: str | Sequence[str] | None= None
depends_on: str | Sequence[str] | None= None

NAME= "uq_linddun_false_positives_user_threat"


def upgrade() -> None:
    # O mesmo formato de repositories.url
    op.execute(r"""
        UPDATE linddun_false_positives
        SET repository = 'https://github.com/' || lower(regexp_replace(
            regexp_replace(repository, '^https?://(www\.)?github\.com/', '', 'i'), '(\.git)?/?$', ''))
    """)
    # De cada utilizador, da mesma ameaça no mesmo repositório fica a marcação mais recente
    op.execute("""
        DELETE FROM linddun_false_positives a USING linddun_false_positives b
        WHERE (a.user_id, a.repository, a.threat_id, a.component_id) = (b.user_id, b.repository, b.threat_id, b.component_id)
          AND (a.created_at, a.id) < (b.created_at, b.id)
    """)
    op.create_unique_constraint(op.f(NAME), "linddun_false_positives", ["user_id", "repository", "threat_id", "component_id"])


def downgrade() -> None:
    op.drop_constraint(op.f(NAME), "linddun_false_positives", type_="unique")
