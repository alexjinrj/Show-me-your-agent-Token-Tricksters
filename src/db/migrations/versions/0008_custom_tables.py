"""Add custom_tables storage for user-uploaded arbitrary BI tables."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008_custom_tables"
down_revision = "0007_workbench_items"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "custom_tables" not in inspector.get_table_names():
        op.create_table(
            "custom_tables",
            sa.Column("table_id", sa.String(length=80), primary_key=True),
            sa.Column("label", sa.String(length=160), nullable=False),
            sa.Column("description", sa.String(length=500), nullable=False),
            sa.Column("columns", sa.JSON(), nullable=False),
            sa.Column("rows", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "custom_tables" in inspector.get_table_names():
        op.drop_table("custom_tables")
