"""Track manual response fields and scoring conflict notes; SQLite platform v13."""
from alembic import op

revision = 'b08_0005'
down_revision = 'b08_0004'
branch_labels = None
depends_on = None


def upgrade():
    conn = op.get_bind()
    conn.exec_driver_sql('ALTER TABLE requirement_responses ADD COLUMN manual_fields_json TEXT')
    conn.exec_driver_sql(
        "ALTER TABLE requirement_items ADD COLUMN review_note TEXT NOT NULL DEFAULT ''"
    )


def downgrade():
    raise RuntimeError('Destructive downgrade is disabled. Restore the verified pre-cutover backup instead.')