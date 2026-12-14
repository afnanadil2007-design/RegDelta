"""Keep a history of corrections to an indexed document's details."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0009_document_corrections"
down_revision = "0008_temporal_evidence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "library_documents",
        sa.Column(
            "corrections",
            postgresql.JSONB(),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column("library_documents", sa.Column("corrected_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("library_documents", "corrected_at")
    op.drop_column("library_documents", "corrections")
