"""kiosk background scene

Revision ID: c4e8b1a7d250
Revises: a1c7f3d92b40
Create Date: 2026-12-13 18:40:00.000000

FR-25 gains one column and no table: `kiosks.background_scene` names one of the
built-in screen scenes (cafe, parking, store). NULL keeps the plain default
scene, and an uploaded picture still wins over the scene.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'c4e8b1a7d250'
down_revision: Union[str, Sequence[str], None] = 'a1c7f3d92b40'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('kiosks', sa.Column('background_scene', sa.String(length=16), nullable=True))
    op.create_check_constraint(
        'kiosks_background_scene_ck', 'kiosks',
        "background_scene IS NULL OR background_scene IN ('cafe', 'parking', 'store')",
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint('kiosks_background_scene_ck', 'kiosks', type_='check')
    op.drop_column('kiosks', 'background_scene')
