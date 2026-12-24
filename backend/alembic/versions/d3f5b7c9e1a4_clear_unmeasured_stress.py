"""days without a stress reading are empty, not -1

Revision ID: d3f5b7c9e1a4
Revises: c0e2a4b6d8f1
Create Date: 2026-12-25

Garmin sends -1 or -2 for a day it could not measure, and the sync used to
store it as a number. The sync now stores nothing (measured_stress); this
clears the days already stored. Garmin's own answer stays in raw_json.
"""

from alembic import op

revision = "d3f5b7c9e1a4"
down_revision = "c0e2a4b6d8f1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for column in ("avg_stress_level", "max_stress_level", "avg_sleep_stress"):
        op.execute(f"UPDATE daily_metric SET {column} = NULL WHERE {column} < 0")


def downgrade() -> None:
    # Nothing to bring back: the negative numbers were never readings.
    pass
