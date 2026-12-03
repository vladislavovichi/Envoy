import sqlalchemy as sa
from alembic import op

revision = "78191a4dd2cd"
down_revision = "2f07dc46a391"


def upgrade() -> None:
    op.add_column("sessions", sa.Column("shared_with", sa.Uuid(), nullable=True))


def downgrade() -> None:
    op.drop_column("sessions", "shared_with")
