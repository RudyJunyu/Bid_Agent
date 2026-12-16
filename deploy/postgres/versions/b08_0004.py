"""Split enterprise asset review/enabled/validity state dimensions; SQLite platform v12."""
import re
from datetime import date, datetime, timedelta, timezone

from alembic import op

revision = 'b08_0004'
down_revision = 'b08_0003'
branch_labels = None
depends_on = None


def _expiry_is_expired(expires_on, today: date) -> bool:
    text = str(expires_on or '').strip()
    if not text:
        return False
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', text):
        return True
    try:
        day = date.fromisoformat(text)
    except ValueError:
        return True
    return day < today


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
    today = datetime.now(timezone(timedelta(hours=8))).date()
    rows = conn.exec_driver_sql(
        'SELECT id,status,expires_on FROM enterprise_assets'
    ).fetchall()
    for row in rows:
        status = row[1]
        review = (
            'draft' if status == 'draft'
            else 'pending_review' if status == 'pending_review'
            else 'approved'
        )
        enabled = 1 if status in {'active', 'expired'} else 0
        validity = (
            'expired'
            if status == 'expired' or _expiry_is_expired(row[2], today)
            else 'valid'
        )
        if review == 'draft':
            projected = 'draft'
        elif review == 'pending_review':
            projected = 'pending_review'
        elif not enabled:
            projected = 'disabled'
        elif validity == 'expired':
            projected = 'expired'
        else:
            projected = 'active'
        conn.exec_driver_sql(
            '''UPDATE enterprise_assets
               SET review_status=%s, enabled=%s, validity_status=%s, status=%s
               WHERE id=%s''',
            (review, enabled, validity, projected, row[0]),
        )


def downgrade():
    raise RuntimeError('Destructive downgrade is disabled. Restore the verified pre-cutover backup instead.')