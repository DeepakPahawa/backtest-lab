"""experiments and experiment jobs

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-05 18:20:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "experiments",
        sa.Column("id", sa.String(length=80), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("spec_hash", sa.String(length=64), nullable=False),
        sa.Column("spec", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("git_commit", sa.String(length=64), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_experiments")),
    )
    with op.batch_alter_table("experiments", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_experiments_name"), ["name"], unique=False)
        batch_op.create_index(batch_op.f("ix_experiments_spec_hash"), ["spec_hash"], unique=False)
        batch_op.create_index(batch_op.f("ix_experiments_status"), ["status"], unique=False)

    op.create_table(
        "experiment_jobs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("experiment_id", sa.String(length=80), nullable=False),
        sa.Column("job_key", sa.String(length=300), nullable=False),
        sa.Column("strategy", sa.String(length=200), nullable=False),
        sa.Column("universe", sa.String(length=200), nullable=False),
        sa.Column("timeframe", sa.String(length=10), nullable=False),
        sa.Column("config_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("cached_from", sa.Integer(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_s", sa.Float(), nullable=True),
        sa.ForeignKeyConstraint(
            ["experiment_id"],
            ["experiments.id"],
            name=op.f("fk_experiment_jobs_experiment_id_experiments"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_experiment_jobs")),
        sa.UniqueConstraint(
            "experiment_id", "job_key", name=op.f("uq_experiment_jobs_experiment_id")
        ),
    )
    with op.batch_alter_table("experiment_jobs", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_experiment_jobs_config_hash"), ["config_hash"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_experiment_jobs_experiment_id"), ["experiment_id"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_experiment_jobs_status"), ["status"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("experiment_jobs", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_experiment_jobs_status"))
        batch_op.drop_index(batch_op.f("ix_experiment_jobs_experiment_id"))
        batch_op.drop_index(batch_op.f("ix_experiment_jobs_config_hash"))
    op.drop_table("experiment_jobs")
    with op.batch_alter_table("experiments", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_experiments_status"))
        batch_op.drop_index(batch_op.f("ix_experiments_spec_hash"))
        batch_op.drop_index(batch_op.f("ix_experiments_name"))
    op.drop_table("experiments")
