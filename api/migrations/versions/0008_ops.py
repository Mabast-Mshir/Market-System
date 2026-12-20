"""ops job runs

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-18
"""

from alembic import op

from migrations.helpers import grant_app

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE ops_job_runs (
            id uuid PRIMARY KEY,
            job text NOT NULL,
            started_at timestamptz NOT NULL,
            finished_at timestamptz NOT NULL,
            ok boolean NOT NULL,
            detail jsonb NOT NULL DEFAULT '{}'::jsonb
        )
        """
    )
    op.execute("CREATE INDEX ops_job_runs_job_started_idx ON ops_job_runs (job, started_at DESC)")
    grant_app("ops_job_runs")


def downgrade() -> None:
    op.execute("DROP TABLE ops_job_runs")
