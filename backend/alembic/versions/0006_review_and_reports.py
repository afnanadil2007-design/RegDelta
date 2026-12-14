"""Store analyst review and immutable report revisions.

Revision ID: 0006_review_and_reports
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0006_review_and_reports"
down_revision = "0005_document_library"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("assessments", sa.Column("analysis", JSONB))
    op.add_column(
        "assessments",
        sa.Column("cancel_requested", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("findings", sa.Column("review", JSONB))
    op.add_column("findings", sa.Column("analysis", JSONB))
    op.create_table(
        "report_revisions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "assessment_id",
            sa.Integer(),
            sa.ForeignKey("assessments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("snapshot", JSONB, nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("assessment_id", "digest", name="uq_report_assessment_digest"),
    )
    op.create_index("ix_report_revisions_assessment_id", "report_revisions", ["assessment_id"])
    op.create_table(
        "workspace_state",
        sa.Column("key", sa.String(80), primary_key=True),
        sa.Column("value", JSONB, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("workspace_state")
    op.drop_table("report_revisions")
    op.drop_column("findings", "analysis")
    op.drop_column("findings", "review")
    op.drop_column("assessments", "cancel_requested")
    op.drop_column("assessments", "analysis")
