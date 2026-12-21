"""Replace the store kiosk scene with the library scene.

Revision ID: f2bgv4lib01
Revises: e9staffcheck01
"""

from alembic import op
import sqlalchemy as sa

revision = "f2bgv4lib01"
down_revision = "e9staffcheck01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The supermarket/store background is removed; those kiosks fall
    # back to the plain neutral background.
    op.execute(
        "UPDATE kiosks SET background_scene = NULL "
        "WHERE background_scene = 'store'"
    )
    op.drop_constraint("kiosks_background_scene_ck", "kiosks", type_="check")
    op.create_check_constraint(
        "kiosks_background_scene_ck", "kiosks",
        "background_scene IS NULL OR "
        "background_scene IN ('cafe', 'parking', 'library')",
    )


def downgrade() -> None:
    op.execute(
        "UPDATE kiosks SET background_scene = NULL "
        "WHERE background_scene = 'library'"
    )
    op.drop_constraint("kiosks_background_scene_ck", "kiosks", type_="check")
    op.create_check_constraint(
        "kiosks_background_scene_ck", "kiosks",
        "background_scene IS NULL OR "
        "background_scene IN ('cafe', 'parking', 'store')",
    )
