import sqlalchemy as sa
from alembic import op

revision = "ee35f8e71a09"
down_revision = "144f39a7d86d"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "personal_calendars",
        sa.Column("enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("personal_calendars", "enabled")
