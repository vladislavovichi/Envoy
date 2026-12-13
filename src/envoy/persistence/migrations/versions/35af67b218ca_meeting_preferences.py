import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "35af67b218ca"
down_revision = "78191a4dd2cd"


def upgrade() -> None:
    op.create_table(
        "meeting_preferences",
        sa.Column("owner_id", sa.Uuid(), primary_key=True),
        sa.Column("preferences", JSONB(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("meeting_preferences")
