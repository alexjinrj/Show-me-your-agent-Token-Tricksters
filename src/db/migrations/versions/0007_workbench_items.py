"""Move coordinator_work_items under Alembic-managed db schema."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007_workbench_items"
down_revision = "0006_crm_runtime_evidence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "coordinator_work_items" not in inspector.get_table_names():
        op.create_table(
            "coordinator_work_items",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("snapshot_id", sa.String(length=36), nullable=False),
            sa.Column("kind", sa.String(length=40), nullable=False),
            sa.Column("payload", sa.JSON(), nullable=False),
        )
    indexes = {
        index["name"] for index in sa.inspect(op.get_bind()).get_indexes("coordinator_work_items")
    }
    if "ix_coordinator_work_items_snapshot_id" not in indexes:
        op.create_index(
            "ix_coordinator_work_items_snapshot_id", "coordinator_work_items", ["snapshot_id"]
        )
    if "ix_coordinator_work_items_kind" not in indexes:
        op.create_index("ix_coordinator_work_items_kind", "coordinator_work_items", ["kind"])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "coordinator_work_items" in inspector.get_table_names():
        op.drop_table("coordinator_work_items")
