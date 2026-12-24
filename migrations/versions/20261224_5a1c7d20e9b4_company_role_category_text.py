"""company_role.category as text (annual reports use long director categories)

Revision ID: 5a1c7d20e9b4
Revises: 8fee5511c650
Create Date: 2026-12-24 18:30:00
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '5a1c7d20e9b4'
down_revision: str | Sequence[str] | None = '8fee5511c650'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column('company_role', 'category', existing_type=sa.String(48), type_=sa.Text(), existing_nullable=True)


def downgrade() -> None:
    op.alter_column('company_role', 'category', existing_type=sa.Text(), type_=sa.String(48), existing_nullable=True,
                    postgresql_using='left(category, 48)')
