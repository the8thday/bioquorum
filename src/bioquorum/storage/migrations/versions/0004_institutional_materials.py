"""Source revision metadata and reference-only material versions."""

from alembic import op
from sqlalchemy import JSON, Column, String, Text

revision = "0004"
down_revision = "0003"


def upgrade() -> None:
    with op.batch_alter_table("material_versions") as change:
        change.alter_column("file_id", existing_type=String(26), nullable=True)
        change.alter_column("hash", existing_type=String(64), nullable=True)
        change.add_column(Column("institution", JSON))
        change.add_column(Column("input_path", Text))


def downgrade() -> None:
    has_new_events = (
        op.get_bind()
        .exec_driver_sql(
            "SELECT 1 FROM events WHERE type IN "
            "('institutional_read_authorized', 'institutional_revision_imported') LIMIT 1"
        )
        .first()
    )
    if has_new_events:
        raise RuntimeError("The old schema cannot represent this project's institutional history")
    with op.batch_alter_table("material_versions") as change:
        change.drop_column("input_path")
        change.drop_column("institution")
        change.alter_column("hash", existing_type=String(64), nullable=False)
        change.alter_column("file_id", existing_type=String(26), nullable=False)
