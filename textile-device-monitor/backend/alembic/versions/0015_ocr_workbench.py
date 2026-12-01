"""Persist OCR batches, durable queue positions and page revisions."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0015_ocr_workbench"
down_revision = "0014_run_groups"
branch_labels = None
depends_on = None


def upgrade():
    data = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
    ts = sa.DateTime(timezone=True)
    op.create_table(
        "ocr_batches",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("browser_key", sa.String(64)),
        sa.Column("created_at", ts, nullable=False),
        sa.Column("expires_at", ts, nullable=False),
    )
    op.create_index("ix_ocr_batches_browser_key", "ocr_batches", ["browser_key"])
    op.create_index("ix_ocr_batches_expires_at", "ocr_batches", ["expires_at"])
    op.create_table(
        "ocr_jobs",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column(
            "batch_id",
            sa.String(32),
            sa.ForeignKey("ocr_batches.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("upload_index", sa.Integer(), nullable=False),
        sa.Column("original_filename", sa.String(256), nullable=False),
        sa.Column("page_range", sa.Text()),
        sa.Column("note", sa.Text()),
        sa.Column("options", data, nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("created_at", ts, nullable=False),
        sa.Column("started_at", ts),
        sa.Column("finished_at", ts),
        sa.Column("error_code", sa.String(128)),
        sa.Column("error_message", sa.Text()),
        sa.Column("attempt", sa.String(32), nullable=False),
        sa.Column("lease_until", ts),
        sa.Column("page_numbers", data, nullable=False),
        sa.Column("completed_numbers", data, nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("review", data, nullable=False),
        sa.UniqueConstraint("batch_id", "upload_index", name="uq_ocr_job_batch_order"),
    )
    op.create_index("ix_ocr_jobs_batch_id", "ocr_jobs", ["batch_id"])
    op.create_index("ix_ocr_jobs_status", "ocr_jobs", ["status"])


def downgrade():
    op.drop_table("ocr_jobs")
    op.drop_table("ocr_batches")
