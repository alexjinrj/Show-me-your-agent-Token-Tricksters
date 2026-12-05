"""Add dataset_imports: which dataset the business tables hold, so it survives a restart."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0010_dataset_imports"
down_revision = "0009_drop_custom_tables"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "dataset_imports" not in sa.inspect(op.get_bind()).get_table_names():
        op.create_table(
            "dataset_imports",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("dataset", sa.String(length=255), nullable=False),
            sa.Column("source_system", sa.String(length=100), nullable=False),
            sa.Column("manifest", sa.JSON(), nullable=False),
            sa.Column("row_counts", sa.JSON(), nullable=False),
            sa.Column("imported_at", sa.DateTime(timezone=True), nullable=False),
        )


def downgrade() -> None:
    op.drop_table("dataset_imports")
