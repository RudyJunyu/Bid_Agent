"""B11+/B12+ section version history; SQLite platform v10."""
from datetime import datetime, timezone
from uuid import uuid4

from alembic import op

revision = 'b08_0002'
down_revision = 'b08_0001'
branch_labels = None
depends_on = None


def upgrade():
    conn = op.get_bind()
    conn.exec_driver_sql('''
        CREATE TABLE bid_section_versions (
            id TEXT PRIMARY KEY,
            section_id TEXT NOT NULL REFERENCES bid_sections(id) ON DELETE CASCADE,
            bid_version_id TEXT NOT NULL REFERENCES bid_versions(id) ON DELETE CASCADE,
            version INTEGER NOT NULL,
            title TEXT NOT NULL,
            body_markdown TEXT NOT NULL,
            change_source TEXT NOT NULL DEFAULT 'manual'
                CHECK(change_source IN (
                    'manual','rule_generate','llm_generate','restore',
                    'seed_placeholder','migration_backfill'
                )),
            job_id TEXT REFERENCES jobs(id) ON DELETE SET NULL,
            restored_from_version_id TEXT REFERENCES bid_section_versions(id) ON DELETE SET NULL,
            created_by TEXT REFERENCES users(id),
            created_at TEXT NOT NULL,
            UNIQUE(section_id, version)
        )
    ''')
    conn.exec_driver_sql('''
        CREATE INDEX ix_bid_section_versions_section
            ON bid_section_versions(section_id, version)
    ''')
    rows = conn.exec_driver_sql(
        '''SELECT s.id,s.bid_version_id,s.title,s.body_markdown,s.updated_at,s.updated_by
           FROM bid_sections s
           WHERE TRIM(COALESCE(s.body_markdown,''))!=''
             AND NOT EXISTS (SELECT 1 FROM bid_section_versions v WHERE v.section_id=s.id)
           ORDER BY s.bid_version_id,s.sort_order,s.id'''
    ).fetchall()
    for row in rows:
        conn.exec_driver_sql(
            '''INSERT INTO bid_section_versions(
                id,section_id,bid_version_id,version,title,body_markdown,change_source,
                job_id,restored_from_version_id,created_by,created_at)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
            (
                f'ssv_{uuid4().hex}',
                row[0],
                row[1],
                1,
                row[2],
                row[3],
                'migration_backfill',
                None,
                None,
                row[5],
                row[4] or datetime.now(timezone.utc).isoformat(),
            ),
        )


def downgrade():
    raise RuntimeError('Destructive downgrade is disabled. Restore the verified pre-cutover backup instead.')