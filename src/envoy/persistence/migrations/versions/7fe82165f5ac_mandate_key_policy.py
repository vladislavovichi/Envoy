import sqlalchemy as sa
from alembic import op

revision = "7fe82165f5ac"
down_revision = "ee35f8e71a09"


def upgrade() -> None:
    op.add_column(
        "owner_keys",
        sa.Column("mandate_key_required", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "owner_keys",
        sa.Column("mandate_key_revision", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("owner_keys", "mandate_key_revision")
    op.drop_column("owner_keys", "mandate_key_required")
