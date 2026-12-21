"""Demo sandbox flag on organisations and users."""
from alembic import op
import sqlalchemy as sa

revision = "c8d3e5f7a9b2"
down_revision = "c9d4e7a1b2f3"
branch_labels = None
depends_on = None

def upgrade():
    op.add_column("organisations", sa.Column("is_demo", sa.Boolean(), nullable=False, server_default=sa.text("false")))
    op.add_column("users", sa.Column("is_demo", sa.Boolean(), nullable=False, server_default=sa.text("false")))

def downgrade():
    op.drop_column("users", "is_demo")
    op.drop_column("organisations", "is_demo")
