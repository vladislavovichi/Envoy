import sqlalchemy as sa
from alembic import op

revision = "2f07dc46a391"
down_revision = "83175b2e31d0"


def upgrade() -> None:
    op.add_column(
        "personal_users",
        sa.Column("app_access", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("personal_users", "app_access")
