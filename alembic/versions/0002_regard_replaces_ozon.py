"""Regard replaces Ozon as the third store

Ozon offers and parser runs (with their errors) are deleted, the store CHECK
constraints allow 'regard' instead of 'ozon', and the marketplace-only parts
(offers.seller, trusted_sellers) are dropped.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-27 21:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _store_checks(stores: str) -> None:
    op.drop_constraint("ck_offers_store", "offers", type_="check")
    op.create_check_constraint("ck_offers_store", "offers", f"store IN ({stores})")
    op.drop_constraint("ck_parser_runs_store", "parser_runs", type_="check")
    op.create_check_constraint("ck_parser_runs_store", "parser_runs", f"store IN ({stores})")


def upgrade() -> None:
    op.execute("DELETE FROM offers WHERE store = 'ozon'")
    # parser_errors go with their runs (ON DELETE CASCADE).
    op.execute("DELETE FROM parser_runs WHERE store = 'ozon'")
    _store_checks("'dns', 'citilink', 'regard'")
    op.drop_column("offers", "seller")
    op.drop_index(op.f("ix_trusted_sellers_name_normalized"), table_name="trusted_sellers")
    op.drop_table("trusted_sellers")


def downgrade() -> None:
    op.create_table(
        "trusted_sellers",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("name_normalized", sa.String(length=200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
    )
    op.create_index(
        op.f("ix_trusted_sellers_name_normalized"), "trusted_sellers", ["name_normalized"], unique=True
    )
    op.add_column("offers", sa.Column("seller", sa.String(length=200), nullable=True))
    op.execute("DELETE FROM offers WHERE store = 'regard'")
    op.execute("DELETE FROM parser_runs WHERE store = 'regard'")
    _store_checks("'dns', 'citilink', 'ozon'")
