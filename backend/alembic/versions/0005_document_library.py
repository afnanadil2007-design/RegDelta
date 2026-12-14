"""Stage and index local, reviewed document uploads.

Revision ID: 0005_document_library
Revises: 0004_evidence_provenance
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0005_document_library"
down_revision = "0004_evidence_provenance"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "library_documents",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("filename", sa.String(180), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("content_sha256", sa.String(64)),
        sa.Column("parser_version", sa.String(64), nullable=False),
        sa.Column("embedding_revision", sa.String(64)),
        sa.Column("classification", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("raw_pdf", sa.LargeBinary()),
        sa.Column("pages", JSONB(), nullable=False),
        sa.Column("warnings", JSONB(), nullable=False),
        sa.Column("reviewed_metadata", JSONB()),
        sa.Column("error", sa.String(255)),
        sa.Column("page_count", sa.Integer(), nullable=False),
        sa.Column("item_count", sa.Integer(), nullable=False),
        sa.Column("circular_id", sa.Integer(), sa.ForeignKey("circulars.id", ondelete="RESTRICT"), unique=True),
        sa.Column("policy_pack_id", sa.Integer(), sa.ForeignKey("policy_packs.id", ondelete="RESTRICT"), unique=True),
        sa.Column("previous_id", sa.Uuid(), sa.ForeignKey("library_documents.id", ondelete="RESTRICT")),
        sa.Column("previous_policy_pack_id", sa.Integer(), sa.ForeignKey("policy_packs.id", ondelete="RESTRICT")),
        sa.Column("effective_from", sa.Date()),
        sa.Column("effective_to", sa.Date()),
        sa.Column("attempt", sa.Uuid()),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("indexed_at", sa.DateTime(timezone=True)),
        sa.Column("archived_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("kind", "sha256", name="uq_library_document_digest"),
    )
    op.create_index("ix_library_documents_previous_policy_pack_id", "library_documents", ["previous_policy_pack_id"])


def downgrade() -> None:
    # Published originals are the source of record for review and exact evidence.
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM library_documents) THEN
                RAISE EXCEPTION 'Restore a pre-upgrade snapshot instead of dropping uploaded originals.';
            END IF;
        END $$;
    """)
    op.drop_table("library_documents")
