from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d1a4f8b6c2e9"
down_revision: str | Sequence[str] | None = "c5e9b2d4f1a7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "deposits",
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("payer", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("charge_id", sa.String(length=64), nullable=False),
        sa.Column("unreported", sa.Boolean(), nullable=False),
        sa.Column("next_due", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("body_ciphertext", sa.LargeBinary(), nullable=False),
        sa.PrimaryKeyConstraint("session_id", "payer"),
        sa.UniqueConstraint("charge_id"),
    )
    op.create_index("ix_deposits_next_due", "deposits", ["next_due"])
    op.create_table(
        "payment_events",
        sa.Column("provider_event_id", sa.String(length=128), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.PrimaryKeyConstraint("provider_event_id"),
    )


def downgrade() -> None:
    op.drop_table("payment_events")
    op.drop_index("ix_deposits_next_due", table_name="deposits")
    op.drop_table("deposits")
