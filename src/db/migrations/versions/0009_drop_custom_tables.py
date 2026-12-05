"""Drop custom_tables: arbitrary uploaded tables are no longer supported.

Every table the app shows now comes from the snapshot of one imported dataset.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009_drop_custom_tables"
down_revision = "0008_custom_tables"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "custom_tables" in sa.inspect(op.get_bind()).get_table_names():
        op.drop_table("custom_tables")


def downgrade() -> None:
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
