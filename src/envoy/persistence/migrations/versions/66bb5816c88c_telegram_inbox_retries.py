import sqlalchemy as sa
from alembic import op

revision = "66bb5816c88c"
down_revision = "0b1c2a306c4d"


def upgrade() -> None:
    op.add_column(
        "telegram_inbox",
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.add_column(
        "telegram_inbox",
        sa.Column("stop_candidate", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "telegram_inbox",
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("telegram_inbox", sa.Column("retry_at", sa.DateTime(timezone=True)))
    op.add_column("telegram_inbox", sa.Column("failure", sa.String(100)))
    op.add_column(
        "telegram_inbox",
        sa.Column("terminal", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_index(
        "ix_telegram_inbox_work",
        "telegram_inbox",
        ["bot_id", "stop_candidate", "position"],
        postgresql_where=sa.text("payload IS NOT NULL AND NOT terminal"),
    )
    op.create_index(
        "ix_telegram_inbox_dialog",
        "telegram_inbox",
        ["bot_id", "connection_id", "chat_id", "position"],
        postgresql_where=sa.text(
            "payload IS NOT NULL AND NOT terminal AND connection_id IS NOT NULL"
        ),
    )


def downgrade() -> None:
    op.drop_index("ix_telegram_inbox_dialog", table_name="telegram_inbox")
    op.drop_index("ix_telegram_inbox_work", table_name="telegram_inbox")
    for name in (
        "terminal",
        "failure",
        "retry_at",
        "attempts",
        "stop_candidate",
        "received_at",
    ):
        op.drop_column("telegram_inbox", name)
