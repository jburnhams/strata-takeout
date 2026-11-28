"""identities table and view my_writing

Revision ID: 3f1d9c2a7b40
Revises: 8d41f0a2b6e7
Create Date: 2026-11-28 19:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '3f1d9c2a7b40'
down_revision: Union[str, Sequence[str], None] = '8d41f0a2b6e7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Table unified.identities (empty until `build --identities`), then unified.my_writing over the schemas that exist."""
    op.create_table(
        'identities',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('platform', sa.String(length=32), nullable=False),
        sa.Column('kind', sa.String(length=16), nullable=False),
        sa.Column('value', sa.Text(), nullable=False),
        sa.Column('work', sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_identities')),
        sa.UniqueConstraint('platform', 'kind', 'value', name=op.f('uq_identities_platform_kind_value')),
    )
    from strata_takeout.unified import view

    view.build_my_writing(op.get_bind())


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP VIEW IF EXISTS unified.my_writing")
    op.drop_table('identities')
