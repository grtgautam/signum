"""kiosk appearance and amounts

Revision ID: a1c7f3d92b40
Revises: 479b66316ecc
Create Date: 2026-12-13 15:10:00.000000

FR-25 adds eight columns to `kiosks` and no table: the screen picture, the
amount mode, the fixed amount and its label, the customer maximum and the
presets. The presets are a JSONB list of at most six {label, amount_minor}
objects, so the schema keeps its thirteen tables.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'a1c7f3d92b40'
down_revision: Union[str, Sequence[str], None] = '479b66316ecc'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'kiosks',
        sa.Column('amount_mode', sa.String(length=16), server_default='customer', nullable=False),
    )
    op.add_column('kiosks', sa.Column('fixed_amount_minor', sa.Integer(), nullable=True))
    op.add_column('kiosks', sa.Column('fixed_label', sa.String(length=80), nullable=True))
    op.add_column('kiosks', sa.Column('max_amount_minor', sa.Integer(), nullable=True))
    op.add_column(
        'kiosks',
        sa.Column('amount_presets', postgresql.JSONB(astext_type=sa.Text()),
                  server_default=sa.text("'[]'::jsonb"), nullable=False),
    )
    op.add_column('kiosks', sa.Column('background_image', sa.LargeBinary(), nullable=True))
    op.add_column('kiosks', sa.Column('background_mime', sa.String(length=32), nullable=True))
    op.add_column(
        'kiosks',
        sa.Column('background_updated_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        'kiosks_amount_mode_ck', 'kiosks', "amount_mode IN ('fixed', 'customer')"
    )
    op.create_check_constraint(
        'kiosks_fixed_amount_ck', 'kiosks',
        'fixed_amount_minor IS NULL OR fixed_amount_minor > 0',
    )
    op.create_check_constraint(
        'kiosks_max_amount_ck', 'kiosks', 'max_amount_minor IS NULL OR max_amount_minor > 0'
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint('kiosks_max_amount_ck', 'kiosks', type_='check')
    op.drop_constraint('kiosks_fixed_amount_ck', 'kiosks', type_='check')
    op.drop_constraint('kiosks_amount_mode_ck', 'kiosks', type_='check')
    op.drop_column('kiosks', 'background_updated_at')
    op.drop_column('kiosks', 'background_mime')
    op.drop_column('kiosks', 'background_image')
    op.drop_column('kiosks', 'amount_presets')
    op.drop_column('kiosks', 'max_amount_minor')
    op.drop_column('kiosks', 'fixed_label')
    op.drop_column('kiosks', 'fixed_amount_minor')
    op.drop_column('kiosks', 'amount_mode')
