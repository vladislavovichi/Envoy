import sqlalchemy as sa
from alembic import op

revision = "9e41a2d70f63"
down_revision = "3c4abb19768e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "caila_model_selection",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.CheckConstraint("id = 1", name="caila_model_selection_singleton"),
    )


def downgrade() -> None:
    op.drop_table("caila_model_selection")
