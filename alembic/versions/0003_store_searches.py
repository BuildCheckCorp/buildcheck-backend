"""Search journal of the per-product parsers

store_searches: when a component was last searched for in a store and whether the
store had it. Without it a part the store does not sell stayed "without a price"
forever and was searched first on every run, so the run budget never reached the
rest of the catalogue.

Filled from the real (non-demo) offers: a part with a real price was found when
that price was saved.

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-28 15:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "store_searches",
        sa.Column("component_id", sa.Integer(), nullable=False),
        sa.Column("store", sa.String(length=16), nullable=False),
        sa.Column("searched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("found", sa.Boolean(), nullable=False),
        sa.CheckConstraint("store IN ('dns', 'citilink', 'regard')", name="ck_store_searches_store"),
        sa.ForeignKeyConstraint(["component_id"], ["components.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("component_id", "store"),
    )
    op.execute(
        "INSERT INTO store_searches (component_id, store, searched_at, found) "
        "SELECT component_id, store, updated_at, true FROM offers WHERE NOT is_demo"
    )


def downgrade() -> None:
    op.drop_table("store_searches")
