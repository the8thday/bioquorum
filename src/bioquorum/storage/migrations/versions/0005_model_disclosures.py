"""Project-scoped researcher decisions about remote model disclosure."""

from alembic import op
from sqlalchemy import Boolean, Column, String, Text, UniqueConstraint

revision = "0005"
down_revision = "0004"


def upgrade() -> None:
    op.create_table(
        "model_disclosures",
        Column("id", String(26), primary_key=True),
        Column("project_id", String(26), nullable=False),
        Column("provider", Text, nullable=False),
        Column("endpoint_host", Text, nullable=False),
        Column("classification", String(16), nullable=False),
        Column("granted", Boolean, nullable=False),
        UniqueConstraint("project_id", "provider"),
    )


def downgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT 1 FROM model_disclosures LIMIT 1").first():
        raise RuntimeError("The old schema cannot enforce this project's disclosure decisions")
    op.drop_table("model_disclosures")
