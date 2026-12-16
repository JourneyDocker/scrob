"""Cache UTC episode air timestamps from Trakt / TVMaze.

Revision ID: airtimestamps
Revises: listautowatch
"""

from alembic import op
import sqlalchemy as sa


revision = "airtimestamps"
down_revision = "listautowatch"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "episode_air_times",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("show_source", sa.String(length=10), nullable=False),
        sa.Column("show_external_id", sa.Integer(), nullable=False),
        sa.Column("season_number", sa.Integer(), nullable=False),
        sa.Column("episode_number", sa.Integer(), nullable=False),
        sa.Column("air_datetime_utc", sa.String(length=32), nullable=False),
        sa.Column("source", sa.String(length=20), nullable=False),
        sa.Column("fetched_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint(
            "show_source", "show_external_id", "season_number", "episode_number",
            name="uq_episode_air_times_key",
        ),
    )
    op.create_index(
        "ix_episode_air_times_show", "episode_air_times", ["show_source", "show_external_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_episode_air_times_show", table_name="episode_air_times")
    op.drop_table("episode_air_times")
