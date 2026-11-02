import sqlalchemy as sa
from alembic import op

revision = "cef7664308dd"
down_revision = "ce841ccf0a52"


def upgrade() -> None:
    op.create_table(
        "summary_settings",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("summary_enabled", sa.Boolean()),
        sa.Column("summary_hour", sa.Integer()),
        sa.CheckConstraint("id = 1", name="summary_settings_singleton"),
        sa.CheckConstraint("summary_hour BETWEEN 0 AND 23", name="summary_settings_hour_range"),
    )


def downgrade() -> None:
    op.drop_table("summary_settings")
