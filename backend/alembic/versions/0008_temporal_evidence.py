"""Record when a supersession date is supported by the source text."""

import sqlalchemy as sa
from alembic import op

revision = "0008_temporal_evidence"
down_revision = "0007_circular_versions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("supersessions", sa.Column("effective_date_source", sa.String(32)))


def downgrade() -> None:
    op.drop_column("supersessions", "effective_date_source")
