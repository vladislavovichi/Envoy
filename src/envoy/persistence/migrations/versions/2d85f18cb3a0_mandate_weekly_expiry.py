import sqlalchemy as sa
from alembic import op

revision = "2d85f18cb3a0"
down_revision = "cef7664308dd"


def upgrade() -> None:
    op.add_column("mandates", sa.Column("activated_at", sa.DateTime(timezone=True)))
    op.execute("UPDATE mandates SET activated_at = CURRENT_TIMESTAMP WHERE status = 'active'")


def downgrade() -> None:
    op.drop_column("mandates", "activated_at")
