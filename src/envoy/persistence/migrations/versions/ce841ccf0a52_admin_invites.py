import sqlalchemy as sa
from alembic import op

revision = "ce841ccf0a52"
down_revision = "ab20e41d5c97"


def upgrade() -> None:
    op.create_table(
        "admin_invites",
        sa.Column("digest", sa.LargeBinary(), primary_key=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "personal_admins",
        sa.Column("user_id", sa.BigInteger(), primary_key=True, autoincrement=False),
    )


def downgrade() -> None:
    op.drop_table("personal_admins")
    op.drop_table("admin_invites")
