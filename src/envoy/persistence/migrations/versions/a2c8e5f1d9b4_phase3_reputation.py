from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a2c8e5f1d9b4"
down_revision: str | Sequence[str] | None = "f4b9d2a7c6e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "reputation_events",
        sa.Column("counterpart", sa.String(length=96), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("counterpart", "session_id", "kind"),
    )


def downgrade() -> None:
    op.drop_table("reputation_events")
