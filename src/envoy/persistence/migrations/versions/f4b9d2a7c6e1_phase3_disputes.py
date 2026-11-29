from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f4b9d2a7c6e1"
down_revision: str | Sequence[str] | None = "e7c2a9d4b1f3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "disputes",
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("claim_hash", sa.LargeBinary(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("body_ciphertext", sa.LargeBinary(), nullable=False),
        sa.PrimaryKeyConstraint("session_id"),
        sa.UniqueConstraint("claim_hash"),
    )


def downgrade() -> None:
    op.drop_table("disputes")
