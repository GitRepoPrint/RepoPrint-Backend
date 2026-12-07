"""merge analysis stages and linddun false positives

Revision ID: b8d0f2a4c6e1
Revises: a7b9c1d3e5f6, d26f4b08e17c
Create Date: 2026-12-07 16:00:00.000000
"""
from collections.abc import Sequence

revision: str= "b8d0f2a4c6e1"
down_revision: str | Sequence[str] | None= ("a7b9c1d3e5f6", "d26f4b08e17c")
branch_labels: str | Sequence[str] | None= None
depends_on: str | Sequence[str] | None= None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
