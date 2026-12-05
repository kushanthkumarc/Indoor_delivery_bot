"""Add rover_links: LAN address of each robot's SMART-MATE ESP32."""
from alembic import op
import sqlalchemy as sa

revision = "9b4c1d7e5a20"
down_revision = "72c1a5e9d031"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "rover_links",
        sa.Column("robot_id", sa.CHAR(36), sa.ForeignKey("robots.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("base_url", sa.String(255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table("rover_links")
