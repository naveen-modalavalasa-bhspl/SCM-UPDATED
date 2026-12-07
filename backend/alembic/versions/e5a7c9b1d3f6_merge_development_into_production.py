"""merge development into production

Revision ID: e5a7c9b1d3f6
Revises: 4352f066f3a2, a3c5e7b9d1f2, b4d6f8a0c2e3
Create Date: 2026-12-07 11:46:24.736921
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'e5a7c9b1d3f6'
down_revision: Union[str, None] = ('4352f066f3a2', 'a3c5e7b9d1f2', 'b4d6f8a0c2e3')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
