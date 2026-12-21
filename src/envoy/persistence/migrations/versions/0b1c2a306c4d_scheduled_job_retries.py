import sqlalchemy as sa
from alembic import op

revision = "0b1c2a306c4d"
down_revision = "2b6e851a9fac"


def upgrade() -> None:
    op.add_column(
        "scheduled_jobs",
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("scheduled_jobs", sa.Column("retry_at", sa.DateTime(timezone=True)))
    op.add_column("scheduled_jobs", sa.Column("failure", sa.String(100)))
    op.create_index(
        "ix_scheduled_jobs_eligible",
        "scheduled_jobs",
        [sa.text("coalesce(retry_at, run_at)"), "key"],
        postgresql_where=sa.text("status = 'pending'"),
    )


def downgrade() -> None:
    op.drop_index("ix_scheduled_jobs_eligible", table_name="scheduled_jobs")
    for name in ("failure", "retry_at", "attempts"):
        op.drop_column("scheduled_jobs", name)
