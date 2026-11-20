import sqlalchemy as sa
from alembic import op

revision = "ba341e05678c"
down_revision = "3ae22464be11"


def upgrade() -> None:
    op.create_table(
        "meeting_bookings",
        sa.Column("owner_id", sa.Uuid(), primary_key=True),
        sa.Column("session_id", sa.Uuid(), primary_key=True),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("starts_at < ends_at", name="meeting_bookings_valid_interval"),
    )
    op.create_index(
        "ix_meeting_bookings_owner_start", "meeting_bookings", ["owner_id", "starts_at"]
    )
    op.create_table(
        "mandate_widget_slots",
        sa.Column("chat_id", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("message_id", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("position", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("selected", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(
            ("chat_id", "message_id"),
            ("mandate_widgets.chat_id", "mandate_widgets.message_id"),
            name="fk_mandate_widget_slots_widget",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "ends_at IS NULL OR starts_at < ends_at", name="mandate_widget_slots_valid_interval"
        ),
    )
    op.execute("""
        INSERT INTO mandate_widget_slots (chat_id, message_id, position, starts_at, selected)
        SELECT widget.chat_id, widget.message_id, slot.position - 1,
               CAST(slot.start AS timestamptz), CAST(slot.selected AS boolean)
        FROM mandate_widgets AS widget,
             ROWS FROM (json_array_elements_text(widget.slots),
                        json_array_elements_text(widget.selected))
             WITH ORDINALITY AS slot (start, selected, position)
        """)
    op.drop_column("mandate_widgets", "selected")
    op.drop_column("mandate_widgets", "slots")


def downgrade() -> None:
    op.add_column(
        "mandate_widgets", sa.Column("slots", sa.JSON(), nullable=False, server_default="[]")
    )
    op.add_column(
        "mandate_widgets", sa.Column("selected", sa.JSON(), nullable=False, server_default="[]")
    )
    op.execute("""
        UPDATE mandate_widgets AS widget
        SET slots = data.slots, selected = data.selected
        FROM (
            SELECT chat_id, message_id,
                   json_agg(starts_at ORDER BY position) AS slots,
                   json_agg(selected ORDER BY position) AS selected
            FROM mandate_widget_slots
            GROUP BY chat_id, message_id
        ) AS data
        WHERE widget.chat_id = data.chat_id AND widget.message_id = data.message_id
        """)
    op.alter_column("mandate_widgets", "selected", server_default=None)
    op.alter_column("mandate_widgets", "slots", server_default=None)
    op.drop_table("mandate_widget_slots")
    op.drop_table("meeting_bookings")
