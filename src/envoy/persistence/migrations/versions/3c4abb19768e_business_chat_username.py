import sqlalchemy as sa
from alembic import op

revision = "3c4abb19768e"
down_revision = "47b61dca32e8"


def upgrade() -> None:
    op.add_column("business_chats", sa.Column("username", sa.String(32)))
    op.alter_column("business_chats", "last_incoming_at", nullable=True)


def downgrade() -> None:
    op.execute("DELETE FROM business_chats WHERE last_incoming_at IS NULL")
    op.alter_column("business_chats", "last_incoming_at", nullable=False)
    op.drop_column("business_chats", "username")
