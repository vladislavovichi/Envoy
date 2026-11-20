import sqlalchemy as sa
from alembic import op

revision = "3ae22464be11"
down_revision = "8bf3149ba8d1"


def upgrade() -> None:
    op.add_column("owner_keys", sa.Column("recovery_key", sa.LargeBinary(), nullable=True))


def downgrade() -> None:
    op.drop_column("owner_keys", "recovery_key")
