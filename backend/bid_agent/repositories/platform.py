"""Additive schema for project access, immutable documents and durable jobs."""
import re
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from bid_agent.core.settings import DB_PATH
from bid_agent.infrastructure.db_connection import transaction, is_postgres, verify_schema


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    return f'{prefix}_{uuid4().hex}'


def init_platform_schema(db_path: Path = DB_PATH) -> None:
    if is_postgres():
        verify_schema()
        return
    with transaction(db_path) as conn:
        conn.execute('PRAGMA journal_mode=WAL')
        conn.executescript('''
        CREATE TABLE IF NOT EXISTS platform_migrations (
            version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL, is_admin INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sessions (
            token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            expires_at REAL NOT NULL, created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ix_sessions_expiry ON sessions(expires_at);
        CREATE TABLE IF NOT EXISTS project_members (
            project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            role TEXT NOT NULL CHECK(role IN ('owner','editor','viewer')),
            PRIMARY KEY(project_id,user_id)
        );
        CREATE TABLE IF NOT EXISTS documents (
            id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            title TEXT NOT NULL, kind TEXT NOT NULL,
            parent_document_id TEXT REFERENCES documents(id) ON DELETE SET NULL, created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ix_documents_project ON documents(project_id);
        CREATE TABLE IF NOT EXISTS document_versions (
            id TEXT PRIMARY KEY, document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            version INTEGER NOT NULL, file_name TEXT NOT NULL, media_type TEXT NOT NULL,
            object_key TEXT NOT NULL, sha256 TEXT NOT NULL, size_bytes INTEGER NOT NULL,
            created_by TEXT NOT NULL REFERENCES users(id), created_at TEXT NOT NULL,
            UNIQUE(document_id,version), UNIQUE(document_id,sha256)
        );
        CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            document_version_id TEXT NOT NULL REFERENCES document_versions(id) ON DELETE CASCADE,
            kind TEXT NOT NULL DEFAULT 'parse', status TEXT NOT NULL,
            options_json TEXT NOT NULL, idempotency_key TEXT NOT NULL, request_hash TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL DEFAULT 3,
            available_at REAL NOT NULL DEFAULT 0, lease_token TEXT, lease_expires_at REAL,
            progress INTEGER NOT NULL DEFAULT 0, stage TEXT NOT NULL DEFAULT 'queued',
            error_code TEXT, error_message TEXT, retryable INTEGER NOT NULL DEFAULT 0,
            created_by TEXT NOT NULL REFERENCES users(id), created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            UNIQUE(project_id,idempotency_key)
        );
        CREATE INDEX IF NOT EXISTS ix_jobs_recovery ON jobs(status,lease_expires_at,available_at);
        CREATE INDEX IF NOT EXISTS ix_jobs_project ON jobs(project_id,created_at);
        CREATE TABLE IF NOT EXISTS parsed_documents (
            id TEXT PRIMARY KEY, job_id TEXT NOT NULL UNIQUE REFERENCES jobs(id) ON DELETE CASCADE,
            document_version_id TEXT NOT NULL REFERENCES document_versions(id) ON DELETE CASCADE,
            parser_version TEXT NOT NULL, result_json TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS job_events (
            sequence INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
            event_type TEXT NOT NULL, payload_json TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ix_job_events_cursor ON job_events(job_id,sequence);
        CREATE TABLE IF NOT EXISTS outbox_events (
            id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
            status TEXT NOT NULL DEFAULT 'pending', available_at REAL NOT NULL DEFAULT 0,
            attempts INTEGER NOT NULL DEFAULT 0, lease_token TEXT, lease_expires_at REAL,
            last_error TEXT, created_at TEXT NOT NULL, published_at TEXT
        );
        CREATE INDEX IF NOT EXISTS ix_outbox_delivery ON outbox_events(status,available_at,lease_expires_at);
        ''')
        conn.execute('INSERT OR IGNORE INTO platform_migrations(version,applied_at) VALUES(1,?)', (now(),))
        # B07 draft: structured requirements with evidence refs.
        conn.executescript('''
        CREATE TABLE IF NOT EXISTS requirement_items (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            document_version_id TEXT NOT NULL REFERENCES document_versions(id) ON DELETE CASCADE,
            job_id TEXT,
            category TEXT NOT NULL,
            field_key TEXT,
            title TEXT NOT NULL,
            raw_text TEXT NOT NULL,
            normalized_value TEXT,
            confidence REAL NOT NULL,
            review_status TEXT NOT NULL DEFAULT 'draft',
            source_refs_json TEXT NOT NULL,
            extractor_version TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ix_requirements_version
            ON requirement_items(document_version_id, category, created_at);
        CREATE INDEX IF NOT EXISTS ix_requirements_project
            ON requirement_items(project_id, review_status);
        ''')
        conn.execute('INSERT OR IGNORE INTO platform_migrations(version,applied_at) VALUES(2,?)', (now(),))
        # Stage gates, bid versions, compliance runs, export artifacts.
        conn.executescript('''
        CREATE TABLE IF NOT EXISTS project_stages (
            project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            stage TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK(status IN ('pending','passed','skipped')),
            reviewer_id TEXT REFERENCES users(id),
            notes TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL,
            PRIMARY KEY(project_id, stage)
        );
        CREATE TABLE IF NOT EXISTS bid_versions (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            document_version_id TEXT REFERENCES document_versions(id) ON DELETE SET NULL,
            title TEXT NOT NULL,
            outline_markdown TEXT NOT NULL,
            outline_json TEXT NOT NULL,
            score_coverage_json TEXT NOT NULL,
            created_by TEXT NOT NULL REFERENCES users(id),
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ix_bid_versions_project
            ON bid_versions(project_id, created_at);
        CREATE TABLE IF NOT EXISTS bid_sections (
            id TEXT PRIMARY KEY,
            bid_version_id TEXT NOT NULL REFERENCES bid_versions(id) ON DELETE CASCADE,
            section_key TEXT NOT NULL,
            title TEXT NOT NULL,
            level INTEGER NOT NULL DEFAULT 1,
            sort_order INTEGER NOT NULL DEFAULT 0,
            body_markdown TEXT NOT NULL DEFAULT '',
            UNIQUE(bid_version_id, section_key)
        );
        CREATE INDEX IF NOT EXISTS ix_bid_sections_version
            ON bid_sections(bid_version_id, sort_order);
        CREATE TABLE IF NOT EXISTS compliance_runs (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            bid_version_id TEXT REFERENCES bid_versions(id) ON DELETE SET NULL,
            document_version_id TEXT REFERENCES document_versions(id) ON DELETE SET NULL,
            checker_version TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'completed',
            summary_json TEXT NOT NULL,
            created_by TEXT NOT NULL REFERENCES users(id),
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ix_compliance_runs_project
            ON compliance_runs(project_id, created_at);
        CREATE TABLE IF NOT EXISTS compliance_findings (
            id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL REFERENCES compliance_runs(id) ON DELETE CASCADE,
            project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            check_name TEXT NOT NULL,
            severity TEXT NOT NULL CHECK(severity IN ('info','low','medium','high','critical')),
            title TEXT NOT NULL,
            detail TEXT NOT NULL,
            requirement_item_id TEXT,
            section_key TEXT,
            evidence_json TEXT NOT NULL DEFAULT '[]',
            decision_status TEXT NOT NULL DEFAULT 'open'
                CHECK(decision_status IN ('open','accepted','waived','fixed')),
            decision_notes TEXT NOT NULL DEFAULT '',
            decided_by TEXT REFERENCES users(id),
            decided_at TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ix_compliance_findings_run
            ON compliance_findings(run_id, severity);
        CREATE INDEX IF NOT EXISTS ix_compliance_findings_project
            ON compliance_findings(project_id, decision_status);
        CREATE TABLE IF NOT EXISTS export_artifacts (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            bid_version_id TEXT NOT NULL REFERENCES bid_versions(id) ON DELETE CASCADE,
            kind TEXT NOT NULL DEFAULT 'docx',
            file_name TEXT NOT NULL,
            object_key TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            size_bytes INTEGER NOT NULL,
            created_by TEXT NOT NULL REFERENCES users(id),
            created_at TEXT NOT NULL,
            force_skip_gate INTEGER NOT NULL DEFAULT 0,
            notes TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS ix_export_artifacts_project
            ON export_artifacts(project_id, created_at);
        ''')
        conn.execute('INSERT OR IGNORE INTO platform_migrations(version,applied_at) VALUES(3,?)', (now(),))
        # B11 draft: section body edit audit columns on bid_sections.
        _ensure_column(conn, 'bid_sections', 'updated_at', 'TEXT')
        _ensure_column(conn, 'bid_sections', 'updated_by', 'TEXT')
        conn.execute('INSERT OR IGNORE INTO platform_migrations(version,applied_at) VALUES(4,?)', (now(),))
        # B13 draft: requirement → section response matrix and missing materials.
        conn.executescript('''
        CREATE TABLE IF NOT EXISTS requirement_responses (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            bid_version_id TEXT NOT NULL REFERENCES bid_versions(id) ON DELETE CASCADE,
            requirement_item_id TEXT NOT NULL REFERENCES requirement_items(id) ON DELETE CASCADE,
            section_id TEXT REFERENCES bid_sections(id) ON DELETE SET NULL,
            response_status TEXT NOT NULL DEFAULT 'uncovered'
                CHECK(response_status IN (
                    'uncovered','mapped','drafted','responded','waived','missing_material'
                )),
            is_mandatory INTEGER NOT NULL DEFAULT 0,
            response_summary TEXT NOT NULL DEFAULT '',
            missing_materials_json TEXT NOT NULL DEFAULT '[]',
            notes TEXT NOT NULL DEFAULT '',
            created_by TEXT NOT NULL REFERENCES users(id),
            created_at TEXT NOT NULL,
            updated_by TEXT REFERENCES users(id),
            updated_at TEXT NOT NULL,
            UNIQUE(bid_version_id, requirement_item_id)
        );
        CREATE INDEX IF NOT EXISTS ix_requirement_responses_bid
            ON requirement_responses(bid_version_id, response_status);
        CREATE INDEX IF NOT EXISTS ix_requirement_responses_project
            ON requirement_responses(project_id, is_mandatory);
        ''')
        conn.execute('INSERT OR IGNORE INTO platform_migrations(version,applied_at) VALUES(5,?)', (now(),))
        # B15 draft: review decision history, run approval, audit trail.
        _ensure_column(conn, 'compliance_runs', 'approval_status', "TEXT NOT NULL DEFAULT 'pending'")
        _ensure_column(conn, 'compliance_runs', 'approved_by', 'TEXT')
        _ensure_column(conn, 'compliance_runs', 'approved_at', 'TEXT')
        _ensure_column(conn, 'compliance_runs', 'approval_notes', "TEXT NOT NULL DEFAULT ''")
        conn.executescript('''
        CREATE TABLE IF NOT EXISTS compliance_decision_events (
            id TEXT PRIMARY KEY,
            finding_id TEXT NOT NULL REFERENCES compliance_findings(id) ON DELETE CASCADE,
            project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            run_id TEXT NOT NULL REFERENCES compliance_runs(id) ON DELETE CASCADE,
            from_status TEXT,
            to_status TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            actor_id TEXT NOT NULL REFERENCES users(id),
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ix_compliance_decision_events_finding
            ON compliance_decision_events(finding_id, created_at);
        CREATE TABLE IF NOT EXISTS audit_logs (
            id TEXT PRIMARY KEY,
            project_id TEXT REFERENCES projects(id) ON DELETE SET NULL,
            actor_id TEXT NOT NULL REFERENCES users(id),
            action TEXT NOT NULL,
            object_type TEXT NOT NULL,
            object_id TEXT NOT NULL,
            summary TEXT NOT NULL,
            detail_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ix_audit_logs_project
            ON audit_logs(project_id, created_at);
        CREATE INDEX IF NOT EXISTS ix_audit_logs_object
            ON audit_logs(object_type, object_id, created_at);
        ''')
        conn.execute('INSERT OR IGNORE INTO platform_migrations(version,applied_at) VALUES(6,?)', (now(),))
        # B09 draft: enterprise assets with immutable attachment versions and project links.
        conn.executescript('''
        CREATE TABLE IF NOT EXISTS enterprise_assets (
            id TEXT PRIMARY KEY,
            organization_key TEXT NOT NULL DEFAULT 'default',
            category TEXT NOT NULL CHECK(category IN (
                'qualification','personnel','financial','performance','case','template','other'
            )),
            title TEXT NOT NULL,
            subject_name TEXT NOT NULL DEFAULT '',
            certificate_no TEXT NOT NULL DEFAULT '',
            issuer TEXT NOT NULL DEFAULT '',
            issued_on TEXT,
            expires_on TEXT,
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK(status IN ('draft','pending_review','active','expired','disabled')),
            review_notes TEXT NOT NULL DEFAULT '',
            tags_json TEXT NOT NULL DEFAULT '[]',
            metadata_json TEXT NOT NULL DEFAULT '{}',
            created_by TEXT NOT NULL REFERENCES users(id),
            created_at TEXT NOT NULL,
            updated_by TEXT REFERENCES users(id),
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ix_enterprise_assets_org_status
            ON enterprise_assets(organization_key, status, category);
        CREATE INDEX IF NOT EXISTS ix_enterprise_assets_expires
            ON enterprise_assets(expires_on, status);
        CREATE TABLE IF NOT EXISTS enterprise_asset_versions (
            id TEXT PRIMARY KEY,
            asset_id TEXT NOT NULL REFERENCES enterprise_assets(id) ON DELETE CASCADE,
            version INTEGER NOT NULL,
            file_name TEXT NOT NULL,
            media_type TEXT NOT NULL,
            object_key TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            size_bytes INTEGER NOT NULL,
            created_by TEXT NOT NULL REFERENCES users(id),
            created_at TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            UNIQUE(asset_id, version),
            UNIQUE(asset_id, sha256)
        );
        CREATE INDEX IF NOT EXISTS ix_enterprise_asset_versions_asset
            ON enterprise_asset_versions(asset_id, version);
        CREATE TABLE IF NOT EXISTS project_asset_links (
            project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            asset_id TEXT NOT NULL REFERENCES enterprise_assets(id) ON DELETE CASCADE,
            linked_by TEXT NOT NULL REFERENCES users(id),
            linked_at TEXT NOT NULL,
            PRIMARY KEY(project_id, asset_id)
        );
        CREATE INDEX IF NOT EXISTS ix_project_asset_links_asset
            ON project_asset_links(asset_id);
        ''')
        conn.execute('INSERT OR IGNORE INTO platform_migrations(version,applied_at) VALUES(7,?)', (now(),))
        # B14 draft: export template metadata and checklist on artifacts.
        _ensure_column(conn, 'export_artifacts', 'template_id', "TEXT NOT NULL DEFAULT 'full'")
        _ensure_column(conn, 'export_artifacts', 'template_version', "TEXT NOT NULL DEFAULT 'export-template-v1'")
        _ensure_column(conn, 'export_artifacts', 'checklist_json', "TEXT NOT NULL DEFAULT '{}'")
        _ensure_column(conn, 'export_artifacts', 'parent_artifact_id', 'TEXT')
        conn.execute('INSERT OR IGNORE INTO platform_migrations(version,applied_at) VALUES(8,?)', (now(),))
        # B10 draft: retrieval index versions for project evidence corpora.
        conn.executescript('''
        CREATE TABLE IF NOT EXISTS index_versions (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            kind TEXT NOT NULL DEFAULT 'keyword'
                CHECK(kind IN ('keyword','hybrid')),
            status TEXT NOT NULL DEFAULT 'ready'
                CHECK(status IN ('building','ready','failed','retired')),
            corpus_stats_json TEXT NOT NULL DEFAULT '{}',
            built_by TEXT NOT NULL REFERENCES users(id),
            built_at TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS ix_index_versions_project
            ON index_versions(project_id, built_at);
        ''')
        conn.execute('INSERT OR IGNORE INTO platform_migrations(version,applied_at) VALUES(9,?)', (now(),))
        # B11+/B12+ draft: immutable section version snapshots for edit history and restore.
        conn.executescript('''
        CREATE TABLE IF NOT EXISTS bid_section_versions (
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
        );
        CREATE INDEX IF NOT EXISTS ix_bid_section_versions_section
            ON bid_section_versions(section_id, version);
        ''')
        _backfill_section_versions(conn)
        conn.execute('INSERT OR IGNORE INTO platform_migrations(version,applied_at) VALUES(10,?)', (now(),))
        # B09+/B10+ draft: parsed asset attachment evidence and confirmed structured fields.
        conn.executescript('''
        CREATE TABLE IF NOT EXISTS enterprise_asset_parses (
            id TEXT PRIMARY KEY,
            asset_version_id TEXT NOT NULL UNIQUE REFERENCES enterprise_asset_versions(id) ON DELETE CASCADE,
            job_id TEXT REFERENCES jobs(id) ON DELETE SET NULL,
            parser_version TEXT NOT NULL,
            parse_method TEXT NOT NULL DEFAULT '',
            result_json TEXT NOT NULL,
            chunk_count INTEGER NOT NULL DEFAULT 0,
            field_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ix_enterprise_asset_parses_version
            ON enterprise_asset_parses(asset_version_id);
        CREATE TABLE IF NOT EXISTS enterprise_asset_fields (
            id TEXT PRIMARY KEY,
            asset_id TEXT NOT NULL REFERENCES enterprise_assets(id) ON DELETE CASCADE,
            asset_version_id TEXT NOT NULL REFERENCES enterprise_asset_versions(id) ON DELETE CASCADE,
            field_key TEXT NOT NULL,
            label TEXT NOT NULL,
            value TEXT NOT NULL DEFAULT '',
            source_refs_json TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'suggested'
                CHECK(status IN ('suggested','confirmed','rejected')),
            confirmed_by TEXT REFERENCES users(id),
            confirmed_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(asset_version_id, field_key)
        );
        CREATE INDEX IF NOT EXISTS ix_enterprise_asset_fields_version
            ON enterprise_asset_fields(asset_version_id, field_key);
        CREATE INDEX IF NOT EXISTS ix_enterprise_asset_fields_asset
            ON enterprise_asset_fields(asset_id, status);
        ''')
        # B09+/B12+ draft: split asset review/enabled/validity state dimensions.
        _ensure_asset_state_columns(conn)
        conn.execute('INSERT OR IGNORE INTO platform_migrations(version,applied_at) VALUES(12,?)', (now(),))
        # B13+/B07+ draft: explicit manual response fields and scoring conflict note.
        _ensure_column(conn, 'requirement_responses', 'manual_fields_json', 'TEXT')
        _ensure_column(conn, 'requirement_items', 'review_note', "TEXT NOT NULL DEFAULT ''")
        conn.execute('INSERT OR IGNORE INTO platform_migrations(version,applied_at) VALUES(13,?)', (now(),))
        # B15+/B13+: approval content fingerprint and independent deviation state.
        _ensure_column(conn, 'compliance_runs', 'content_hash', "TEXT NOT NULL DEFAULT ''")
        _ensure_column(
            conn, 'requirement_responses', 'deviation_status',
            "TEXT NOT NULL DEFAULT 'pending_review'",
        )
        _ensure_column(
            conn, 'requirement_responses', 'deviation_description',
            "TEXT NOT NULL DEFAULT ''",
        )
        _ensure_column(conn, 'requirement_responses', 'deviation_confirmed_by', 'TEXT')
        _ensure_column(conn, 'requirement_responses', 'deviation_confirmed_at', 'TEXT')
        conn.execute('INSERT OR IGNORE INTO platform_migrations(version,applied_at) VALUES(14,?)', (now(),))
        # B15+ round 7: keep deviation editor identity separate from the ordinary
        # row operator (updated_by) so unrelated matrix rebuilds/notes edits do
        # not invalidate a legitimate independent approval.
        _ensure_column(conn, 'requirement_responses', 'deviation_edited_by', 'TEXT')
        _ensure_column(conn, 'requirement_responses', 'deviation_edited_at', 'TEXT')
        conn.execute(
            '''UPDATE requirement_responses
               SET deviation_edited_by=updated_by, deviation_edited_at=updated_at
               WHERE deviation_edited_by IS NULL AND (
                   COALESCE(deviation_status,'pending_review') != 'pending_review'
                   OR COALESCE(deviation_description,'') != ''
                   OR deviation_confirmed_by IS NOT NULL
                   OR deviation_confirmed_at IS NOT NULL
               )'''
        )
        conn.execute('INSERT OR IGNORE INTO platform_migrations(version,applied_at) VALUES(15,?)', (now(),))
        # Round 10: independent, reasoned and separately approved requirement rejections.
        _ensure_column(conn, 'requirement_items', 'rejection_request_id', 'TEXT')
        conn.executescript('''
        CREATE TABLE IF NOT EXISTS requirement_rejection_requests (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            requirement_item_id TEXT NOT NULL REFERENCES requirement_items(id) ON DELETE CASCADE,
            reason TEXT NOT NULL CHECK(length(trim(reason)) > 0),
            requested_by TEXT NOT NULL,
            requested_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK(status IN ('pending','approved','rejected','cancelled')),
            decided_by TEXT,
            decided_at TEXT,
            decision_note TEXT NOT NULL DEFAULT ''
        );
        CREATE UNIQUE INDEX IF NOT EXISTS ix_requirement_rejection_pending
            ON requirement_rejection_requests(requirement_item_id)
            WHERE status='pending';
        CREATE INDEX IF NOT EXISTS ix_requirement_rejection_project
            ON requirement_rejection_requests(project_id, status, requested_at);
        ''')
        conn.execute('INSERT OR IGNORE INTO platform_migrations(version,applied_at) VALUES(16,?)', (now(),))
    # SQLite cannot drop NOT NULL in place; rebuild jobs outside the transaction with FKs off.
    _upgrade_jobs_for_asset_parse(db_path)


def _ensure_asset_state_columns(conn) -> None:
    """SQLite platform v12: preserve expired evidence across disable/enable states."""
    columns = {row[1] for row in conn.execute('PRAGMA table_info(enterprise_assets)').fetchall()}
    if {'review_status', 'enabled', 'validity_status'} <= columns:
        _sync_asset_status_projection(conn)
        return
    _ensure_column(conn, 'enterprise_assets', 'review_status', "TEXT NOT NULL DEFAULT 'draft'")
    _ensure_column(conn, 'enterprise_assets', 'enabled', 'INTEGER NOT NULL DEFAULT 0')
    _ensure_column(conn, 'enterprise_assets', 'validity_status', "TEXT NOT NULL DEFAULT 'valid'")
    today = datetime.now(timezone(timedelta(hours=8))).date()
    rows = conn.execute(
        'SELECT id,status,expires_on FROM enterprise_assets'
    ).fetchall()
    for row in rows:
        status = row['status']
        review = (
            'draft' if status == 'draft'
            else 'pending_review' if status == 'pending_review'
            else 'approved'
        )
        enabled = 1 if status in {'active', 'expired'} else 0
        validity = (
            'expired'
            if status == 'expired' or _asset_expiry_is_expired(row['expires_on'], today)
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
        conn.execute(
            '''UPDATE enterprise_assets
               SET review_status=?, enabled=?, validity_status=?, status=?
               WHERE id=?''',
            (review, enabled, validity, projected, row['id']),
        )


def _sync_asset_status_projection(conn) -> None:
    """Idempotently repair legacy v12 rows whose compat status skipped projection."""
    conn.execute(
        '''UPDATE enterprise_assets
           SET status=CASE
               WHEN review_status='draft' THEN 'draft'
               WHEN review_status='pending_review' THEN 'pending_review'
               WHEN enabled=0 THEN 'disabled'
               WHEN validity_status='expired' THEN 'expired'
               ELSE 'active'
           END
           WHERE status != CASE
               WHEN review_status='draft' THEN 'draft'
               WHEN review_status='pending_review' THEN 'pending_review'
               WHEN enabled=0 THEN 'disabled'
               WHEN validity_status='expired' THEN 'expired'
               ELSE 'active'
           END'''
    )


def _asset_expiry_is_expired(expires_on: str | None, today: date) -> bool:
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


def _upgrade_jobs_for_asset_parse(db_path: Path) -> None:
    """SQLite platform v11: allow asset_parse jobs to omit document_version_id."""
    if not db_path.is_file():
        return
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        columns = {row[1] for row in conn.execute('PRAGMA table_info(jobs)').fetchall()}
        if not columns or 'asset_version_id' in columns:
            if columns:
                conn.execute(
                    'INSERT OR IGNORE INTO platform_migrations(version,applied_at) VALUES(11,?)',
                    (now(),),
                )
                conn.commit()
            return
        conn.execute('PRAGMA foreign_keys=OFF')
        conn.execute('BEGIN IMMEDIATE')
        try:
            conn.execute('DROP TABLE IF EXISTS jobs_v11')
            conn.execute('''
                CREATE TABLE jobs_v11 (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                    document_version_id TEXT REFERENCES document_versions(id) ON DELETE CASCADE,
                    kind TEXT NOT NULL DEFAULT 'parse',
                    status TEXT NOT NULL,
                    options_json TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    request_hash TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 3,
                    available_at REAL NOT NULL DEFAULT 0,
                    lease_token TEXT,
                    lease_expires_at REAL,
                    progress INTEGER NOT NULL DEFAULT 0,
                    stage TEXT NOT NULL DEFAULT 'queued',
                    error_code TEXT,
                    error_message TEXT,
                    retryable INTEGER NOT NULL DEFAULT 0,
                    created_by TEXT NOT NULL REFERENCES users(id),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    asset_version_id TEXT REFERENCES enterprise_asset_versions(id) ON DELETE CASCADE,
                    UNIQUE(project_id,idempotency_key)
                )
            ''')
            conn.execute('''
                INSERT INTO jobs_v11(
                    id,project_id,document_version_id,kind,status,options_json,idempotency_key,
                    request_hash,attempts,max_attempts,available_at,lease_token,lease_expires_at,
                    progress,stage,error_code,error_message,retryable,created_by,created_at,updated_at,
                    asset_version_id)
                SELECT id,project_id,document_version_id,kind,status,options_json,idempotency_key,
                    request_hash,attempts,max_attempts,available_at,lease_token,lease_expires_at,
                    progress,stage,error_code,error_message,retryable,created_by,created_at,updated_at,
                    NULL
                FROM jobs
            ''')
            conn.execute('DROP TABLE jobs')
            conn.execute('ALTER TABLE jobs_v11 RENAME TO jobs')
            conn.execute('CREATE INDEX ix_jobs_recovery ON jobs(status,lease_expires_at,available_at)')
            conn.execute('CREATE INDEX ix_jobs_project ON jobs(project_id,created_at)')
            conn.execute('CREATE INDEX ix_jobs_asset_version ON jobs(asset_version_id)')
            violations = conn.execute('PRAGMA foreign_key_check').fetchall()
            if violations:
                raise RuntimeError(f'jobs v11 migration foreign_key_check failed: {len(violations)}')
            conn.execute(
                'INSERT OR IGNORE INTO platform_migrations(version,applied_at) VALUES(11,?)',
                (now(),),
            )
            conn.execute('COMMIT')
        except Exception:
            conn.execute('ROLLBACK')
            raise
        conn.execute('PRAGMA foreign_keys=ON')
    finally:
        conn.close()


def _backfill_section_versions(conn) -> None:
    """Give sections that predate v10 a first snapshot so history is never empty."""
    rows = conn.execute(
        '''SELECT s.id,s.bid_version_id,s.title,s.body_markdown,s.updated_at,s.updated_by
           FROM bid_sections s
           WHERE TRIM(COALESCE(s.body_markdown,''))!=''
             AND NOT EXISTS (SELECT 1 FROM bid_section_versions v WHERE v.section_id=s.id)
           ORDER BY s.bid_version_id,s.sort_order,s.id'''
    ).fetchall()
    timestamp = now()
    for row in rows:
        conn.execute(
            '''INSERT INTO bid_section_versions(
                id,section_id,bid_version_id,version,title,body_markdown,change_source,
                job_id,restored_from_version_id,created_by,created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
            (
                new_id('ssv'),
                row[0] if isinstance(row, tuple) else row['id'],
                row[1] if isinstance(row, tuple) else row['bid_version_id'],
                1,
                row[2] if isinstance(row, tuple) else row['title'],
                row[3] if isinstance(row, tuple) else row['body_markdown'],
                'migration_backfill',
                None,
                None,
                row[5] if isinstance(row, tuple) else row['updated_by'],
                (row[4] if isinstance(row, tuple) else row['updated_at']) or timestamp,
            ),
        )


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, decl: str) -> None:
    existing = {
        row[1] for row in conn.execute(f'PRAGMA table_info({table})').fetchall()
    }
    if column not in existing:
        conn.execute(f'ALTER TABLE {table} ADD COLUMN {column} {decl}')


class NotFoundError(ValueError):
    pass


class ConflictError(ValueError):
    pass


class ForbiddenError(ValueError):
    pass


def reraise_domain_exception(exc: BaseException) -> None:
    """Let domain 404/409/403 handlers in main.py render real status codes.

    Domain errors subclass ValueError so direct repository unit tests keep their
    ``pytest.raises(ValueError)`` contract, but HTTP route ``except ValueError``
    blocks must call this first instead of flattening them into HTTP 400.
    """
    if isinstance(exc, (NotFoundError, ConflictError, ForbiddenError)):
        raise exc
