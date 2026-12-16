"""Split enterprise asset review/enabled/validity state dimensions; SQLite platform v12."""
from alembic import op

revision = 'b08_0004'
down_revision = 'b08_0003'
branch_labels = None
depends_on = None


def upgrade():
    conn = op.get_bind()
    conn.exec_driver_sql(
        "ALTER TABLE enterprise_assets ADD COLUMN review_status TEXT NOT NULL DEFAULT 'draft'"
    )
    conn.exec_driver_sql(
        'ALTER TABLE enterprise_assets ADD COLUMN enabled INTEGER NOT NULL DEFAULT 0'
    )
    conn.exec_driver_sql(
        "ALTER TABLE enterprise_assets ADD COLUMN validity_status TEXT NOT NULL DEFAULT 'valid'"
    )
    conn.exec_driver_sql(
        '''UPDATE enterprise_assets SET
             review_status=CASE WHEN status='draft' THEN 'draft'
                                WHEN status='pending_review' THEN 'pending_review'
                                ELSE 'approved' END,
             enabled=CASE WHEN status IN ('active','expired') THEN 1 ELSE 0 END,
             validity_status=CASE WHEN status='expired' THEN 'expired' ELSE 'valid' END'''
    )


def downgrade():
    raise RuntimeError('Destructive downgrade is disabled. Restore the verified pre-cutover backup instead.')