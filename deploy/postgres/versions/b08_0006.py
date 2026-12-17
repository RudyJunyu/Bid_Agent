"""Track approval content fingerprints and independent deviation state; SQLite platform v14."""
from alembic import op

revision = 'b08_0006'
down_revision = 'b08_0005'
branch_labels = None
depends_on = None


def upgrade():
    conn = op.get_bind()
    conn.exec_driver_sql(
        "ALTER TABLE compliance_runs ADD COLUMN content_hash TEXT NOT NULL DEFAULT ''"
    )
    conn.exec_driver_sql(
        "ALTER TABLE requirement_responses ADD COLUMN deviation_status "
        "TEXT NOT NULL DEFAULT 'pending_review'"
    )
    conn.exec_driver_sql(
        "ALTER TABLE requirement_responses ADD COLUMN deviation_description "
        "TEXT NOT NULL DEFAULT ''"
    )
    conn.exec_driver_sql(
        "ALTER TABLE requirement_responses ADD COLUMN deviation_confirmed_by TEXT"
    )
    conn.exec_driver_sql(
        "ALTER TABLE requirement_responses ADD COLUMN deviation_confirmed_at TEXT"
    )


def downgrade():
    raise RuntimeError('Destructive downgrade is disabled. Restore the verified pre-cutover backup instead.')