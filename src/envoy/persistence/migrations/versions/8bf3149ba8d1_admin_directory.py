import sqlalchemy as sa
from alembic import op

revision = "8bf3149ba8d1"
down_revision = "2d85f18cb3a0"


def upgrade() -> None:
    op.add_column("admin_invites", sa.Column("issuer_id", sa.BigInteger()))
    op.create_table(
        "personal_users",
        sa.Column("user_id", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("name", sa.String(160)),
        sa.Column("username", sa.String(64)),
    )
    op.execute(
        "INSERT INTO personal_users (user_id) "
        "SELECT user_id FROM personal_admins "
        "UNION SELECT user_id FROM personal_subscriptions "
        "UNION SELECT owner_user_id FROM business_connections"
    )


def downgrade() -> None:
    op.drop_table("personal_users")
    op.drop_column("admin_invites", "issuer_id")
