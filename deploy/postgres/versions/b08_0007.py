"""Separate deviation editor identity from ordinary row operator; SQLite platform v15."""
from alembic import op

revision = 'b08_0007'
down_revision = 'b08_0006'
branch_labels = None
depends_on = None


def upgrade():
    conn = op.get_bind()
    conn.exec_driver_sql(
        "ALTER TABLE requirement_responses ADD COLUMN deviation_edited_by TEXT"
    )
    conn.exec_driver_sql(
        "ALTER TABLE requirement_responses ADD COLUMN deviation_edited_at TEXT"
    )
    conn.exec_driver_sql(
        """UPDATE requirement_responses
           SET deviation_edited_by=updated_by, deviation_edited_at=updated_at
           WHERE deviation_edited_by IS NULL AND (
               COALESCE(deviation_status,'pending_review') != 'pending_review'
               OR COALESCE(deviation_description,'') != ''
               OR deviation_confirmed_by IS NOT NULL
               OR deviation_confirmed_at IS NOT NULL
           )"""
    )


def downgrade():
    raise RuntimeError('Destructive downgrade is disabled. Restore the verified pre-cutover backup instead.')