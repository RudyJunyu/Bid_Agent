"""Enterprise asset attachment parsing and structured field confirmation; SQLite platform v11."""
from alembic import op

revision = 'b08_0003'
down_revision = 'b08_0002'
branch_labels = None
depends_on = None


def upgrade():
    conn = op.get_bind()
    conn.exec_driver_sql('ALTER TABLE jobs ALTER COLUMN document_version_id DROP NOT NULL')
    conn.exec_driver_sql(
        'ALTER TABLE jobs ADD COLUMN asset_version_id TEXT '
        'REFERENCES enterprise_asset_versions(id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED'
    )
    conn.exec_driver_sql('CREATE INDEX ix_jobs_asset_version ON jobs(asset_version_id)')
    conn.exec_driver_sql('''
        CREATE TABLE enterprise_asset_parses (
            id TEXT PRIMARY KEY,
            asset_version_id TEXT NOT NULL UNIQUE REFERENCES enterprise_asset_versions(id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
            job_id TEXT REFERENCES jobs(id) ON DELETE SET NULL DEFERRABLE INITIALLY DEFERRED,
            parser_version TEXT NOT NULL,
            parse_method TEXT NOT NULL DEFAULT '',
            result_json TEXT NOT NULL,
            chunk_count INTEGER NOT NULL DEFAULT 0,
            field_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    ''')
    conn.exec_driver_sql(
        'CREATE INDEX ix_enterprise_asset_parses_version ON enterprise_asset_parses(asset_version_id)'
    )
    conn.exec_driver_sql('''
        CREATE TABLE enterprise_asset_fields (
            id TEXT PRIMARY KEY,
            asset_id TEXT NOT NULL REFERENCES enterprise_assets(id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
            asset_version_id TEXT NOT NULL REFERENCES enterprise_asset_versions(id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
            field_key TEXT NOT NULL,
            label TEXT NOT NULL,
            value TEXT NOT NULL DEFAULT '',
            source_refs_json TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'suggested'
                CHECK(status IN ('suggested','confirmed','rejected')),
            confirmed_by TEXT REFERENCES users(id) DEFERRABLE INITIALLY DEFERRED,
            confirmed_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(asset_version_id, field_key)
        )
    ''')
    conn.exec_driver_sql(
        'CREATE INDEX ix_enterprise_asset_fields_version '
        'ON enterprise_asset_fields(asset_version_id, field_key)'
    )
    conn.exec_driver_sql(
        'CREATE INDEX ix_enterprise_asset_fields_asset '
        'ON enterprise_asset_fields(asset_id, status)'
    )


def downgrade():
    raise RuntimeError('Destructive downgrade is disabled. Restore the verified pre-cutover backup instead.')