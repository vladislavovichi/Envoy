import sqlalchemy as sa
from alembic import op

revision = "47b61dca32e8"
down_revision = "35af67b218ca"


def upgrade() -> None:
    op.create_table(
        "telegram_inbox",
        sa.Column("position", sa.BigInteger(), primary_key=True),
        sa.Column("bot_id", sa.BigInteger(), nullable=False),
        sa.Column("update_id", sa.BigInteger(), nullable=False),
        sa.Column("connection_id", sa.String(128)),
        sa.Column("chat_id", sa.BigInteger()),
        sa.Column("payload", sa.LargeBinary()),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("bot_id", "update_id"),
    )
    op.create_index(
        "ix_telegram_inbox_pending",
        "telegram_inbox",
        ["bot_id", "position"],
        postgresql_where=sa.text("payload IS NOT NULL"),
    )
    op.create_index(
        "ix_telegram_inbox_completed",
        "telegram_inbox",
        ["bot_id", "completed_at"],
        postgresql_where=sa.text("completed_at IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_table("telegram_inbox")
