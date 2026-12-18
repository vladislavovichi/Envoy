import sqlalchemy as sa
from alembic import op

revision = "2b6e851a9fac"
down_revision = "9e41a2d70f63"


def upgrade() -> None:
    op.add_column("business_chats", sa.Column("first_name", sa.String(160)))


def downgrade() -> None:
    op.drop_column("business_chats", "first_name")
