"""view emails_all

Revision ID: 8d41f0a2b6e7
Revises: 5c2c743c5911
Create Date: 2026-11-28 18:10:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '8d41f0a2b6e7'
down_revision: Union[str, Sequence[str], None] = '5c2c743c5911'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create unified.emails_all over the gmail schema if it exists (see strata_takeout.unified.view)."""
    from strata_takeout.unified import view

    view.build_emails(op.get_bind())


def downgrade() -> None:
    """Drop the view."""
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP VIEW IF EXISTS unified.emails_all")
