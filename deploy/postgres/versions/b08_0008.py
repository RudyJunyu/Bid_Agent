"""Independent requirement rejection requests; SQLite platform v16."""
from alembic import op

revision = 'b08_0008'
down_revision = 'b08_0007'
branch_labels = None
depends_on = None


def upgrade():
    conn = op.get_bind()
    conn.exec_driver_sql('ALTER TABLE requirement_items ADD COLUMN rejection_request_id TEXT')
    conn.exec_driver_sql('''
        CREATE TABLE requirement_rejection_requests (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
            requirement_item_id TEXT NOT NULL REFERENCES requirement_items(id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
            reason TEXT NOT NULL CHECK(length(trim(reason)) > 0),
            requested_by TEXT NOT NULL,
            requested_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK(status IN ('pending','approved','rejected','cancelled')),
            decided_by TEXT,
            decided_at TEXT,
            decision_note TEXT NOT NULL DEFAULT ''
        )
    ''')
    conn.exec_driver_sql(
        "CREATE UNIQUE INDEX ix_requirement_rejection_pending "
        "ON requirement_rejection_requests(requirement_item_id) WHERE status='pending'"
    )
    conn.exec_driver_sql(
        'CREATE INDEX ix_requirement_rejection_project '
        'ON requirement_rejection_requests(project_id, status, requested_at)'
    )


def downgrade():
    raise RuntimeError('Destructive downgrade is disabled. Restore the verified pre-cutover backup instead.')
