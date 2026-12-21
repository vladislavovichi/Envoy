import sqlalchemy as sa
from alembic import op

revision = "144f39a7d86d"
down_revision = "66bb5816c88c"


def upgrade() -> None:
    op.create_table(
        "telegram_deliveries",
        sa.Column("key", sa.String(200), primary_key=True),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("message_id", sa.BigInteger(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("telegram_deliveries")
