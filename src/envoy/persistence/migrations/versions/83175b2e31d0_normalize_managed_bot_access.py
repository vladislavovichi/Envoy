import sqlalchemy as sa
from alembic import op

revision = "83175b2e31d0"
down_revision = "ba341e05678c"


def upgrade() -> None:
    op.create_table(
        "managed_bot_trusted_users",
        sa.Column("owner_id", sa.Uuid(), primary_key=True),
        sa.Column("request_id", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("user_id", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ("owner_id", "request_id"),
            ("managed_bots.owner_id", "managed_bots.request_id"),
            name="fk_managed_bot_trusted_users_bot",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "owner_id", "request_id", "position", name="uq_managed_bot_trusted_users_position"
        ),
    )
    op.execute("""
        INSERT INTO managed_bot_trusted_users (owner_id, request_id, user_id, position)
        SELECT bot.owner_id, bot.request_id, CAST(trusted.user_id AS bigint),
               min(trusted.position) - 1
        FROM managed_bots AS bot,
             json_array_elements_text(bot.trusted) WITH ORDINALITY AS trusted (user_id, position)
        GROUP BY bot.owner_id, bot.request_id, CAST(trusted.user_id AS bigint)
        """)
    op.drop_column("managed_bots", "trusted")
    op.drop_index("ix_mandates_owner_id", table_name="mandates")


def downgrade() -> None:
    op.create_index("ix_mandates_owner_id", "mandates", ["owner_id"])
    op.add_column(
        "managed_bots", sa.Column("trusted", sa.JSON(), nullable=False, server_default="[]")
    )
    op.execute("""
        UPDATE managed_bots AS bot
        SET trusted = data.trusted
        FROM (
            SELECT owner_id, request_id, json_agg(user_id ORDER BY position) AS trusted
            FROM managed_bot_trusted_users
            GROUP BY owner_id, request_id
        ) AS data
        WHERE bot.owner_id = data.owner_id AND bot.request_id = data.request_id
        """)
    op.alter_column("managed_bots", "trusted", server_default=None)
    op.drop_table("managed_bot_trusted_users")
