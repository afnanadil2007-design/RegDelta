"""Preserve changed originals as explicitly linked circular revisions."""

import sqlalchemy as sa
from alembic import op

revision = "0007_circular_versions"
down_revision = "0006_review_and_reports"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "circulars",
        sa.Column("source_version_number", sa.Integer(), nullable=False, server_default="1"),
    )
    op.create_check_constraint(
        "ck_circulars_source_version_positive", "circulars", "source_version_number > 0"
    )
    op.drop_index("ix_circulars_circular_number", table_name="circulars")
    op.create_unique_constraint(
        "uq_circulars_number_source_version",
        "circulars",
        ["circular_number", "source_version_number"],
    )
    op.add_column("library_documents", sa.Column("previous_circular_id", sa.Integer()))
    op.create_foreign_key(
        "fk_library_documents_previous_circular_id",
        "library_documents",
        "circulars",
        ["previous_circular_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_unique_constraint(
        "uq_library_documents_previous_circular_id", "library_documents", ["previous_circular_id"]
    )


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM circulars WHERE source_version_number > 1)
            OR EXISTS (
                SELECT 1 FROM library_documents WHERE reviewed_metadata->>'previous_circular_id' IS NOT NULL
            ) THEN
                RAISE EXCEPTION 'Restore a pre-upgrade snapshot instead of dropping circular revision history.';
            END IF;
        END $$;
    """)
    op.drop_constraint(
        "uq_library_documents_previous_circular_id", "library_documents", type_="unique"
    )
    op.drop_constraint(
        "fk_library_documents_previous_circular_id", "library_documents", type_="foreignkey"
    )
    op.drop_column("library_documents", "previous_circular_id")
    op.drop_constraint("uq_circulars_number_source_version", "circulars", type_="unique")
    op.create_index("ix_circulars_circular_number", "circulars", ["circular_number"], unique=True)
    op.drop_constraint("ck_circulars_source_version_positive", "circulars", type_="check")
    op.drop_column("circulars", "source_version_number")
