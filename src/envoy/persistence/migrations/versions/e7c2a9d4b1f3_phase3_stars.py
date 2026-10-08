from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e7c2a9d4b1f3"
down_revision: str | Sequence[str] | None = "d1a4f8b6c2e9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "stars_charges",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("payer", sa.BigInteger(), nullable=False),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("telegram_charge_id", sa.String(length=256), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("telegram_charge_id"),
    )
    op.create_table(
        "stars_gifts",
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("recipient", sa.BigInteger(), nullable=False),
        sa.Column("gift_id", sa.String(length=64), nullable=False),
        sa.Column("star_count", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("key"),
    )


def downgrade() -> None:
    op.drop_table("stars_gifts")
    op.drop_table("stars_charges")
