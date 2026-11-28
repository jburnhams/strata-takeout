"""views contacts_all and events_all

Revision ID: a1c4e7b90d23
Revises: 3f1d9c2a7b40
Create Date: 2026-11-28 20:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a1c4e7b90d23'
down_revision: Union[str, Sequence[str], None] = '3f1d9c2a7b40'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create unified.contacts_all and unified.events_all over the pim and iphone schemas that exist now (see strata_takeout.unified.view)."""
    from strata_takeout.unified import view

    view.build_pim(op.get_bind())


def downgrade() -> None:
    """Drop the views."""
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP VIEW IF EXISTS unified.contacts_all")
        op.execute("DROP VIEW IF EXISTS unified.events_all")
