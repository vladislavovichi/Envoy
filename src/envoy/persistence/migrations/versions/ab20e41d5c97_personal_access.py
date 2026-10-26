import sqlalchemy as sa
from alembic import op

revision = "ab20e41d5c97"
down_revision = "a2c8e5f1d9b4"


def upgrade() -> None:
    op.create_table(
        "personal_subscriptions",
        sa.Column("user_id", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("balance", sa.Integer(), nullable=False),
    )
    op.create_table(
        "personal_calendars",
        sa.Column("owner_id", sa.Uuid(), primary_key=True),
        sa.Column("credentials", sa.LargeBinary(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("personal_calendars")
    op.drop_table("personal_subscriptions")
