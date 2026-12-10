"""Create project-scoped candidate records and their optimistic revision."""

from alembic import op
from sqlalchemy import JSON, Column, Integer, String

revision = "0006"
down_revision = "0005"


def upgrade() -> None:
    op.create_table(
        "candidate_ledgers",
        Column("id", String(26), primary_key=True),
        Column("revision", String(26), nullable=False),
    )
    op.create_table(
        "candidate_records",
        Column("project_id", String(26), primary_key=True),
        Column("kind", String(24), primary_key=True),
        Column("id", String(26), primary_key=True),
        Column("owner_id", String(26), nullable=False),
        Column("created_seq", Integer, nullable=False),
        Column("data", JSON, nullable=False),
    )
    op.create_index("ix_candidate_records_owner_id", "candidate_records", ["owner_id"])


def downgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT 1 FROM candidate_ledgers LIMIT 1").first():
        raise RuntimeError("The old schema cannot represent the candidate ledger")
    op.drop_table("candidate_records")
    op.drop_table("candidate_ledgers")
