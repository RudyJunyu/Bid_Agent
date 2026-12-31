"""Database-backed background parsing for enterprise asset attachments."""
from __future__ import annotations

import json

from bid_agent.infrastructure.object_store import object_store
from bid_agent.repositories import asset_parsing, assets, audit, jobs
from bid_agent.repositories.platform import NotFoundError
from bid_agent.schemas.documents import ParseOptions
from bid_agent.services import asset_parsing as asset_parsing_service
from bid_agent.services.document_parser import parse_version
from bid_agent.services.job_runtime import heartbeat, principal
from bid_agent.services.parse_jobs import is_transient_error, safe_error

KIND = 'asset_parse'


def start(
    project_id: str,
    asset_id: str,
    user,
    *,
    version_id: str | None = None,
    parse_method: str = 'auto',
    idempotency_key: str,
) -> dict:
    asset = assets.get_asset(asset_id, user)
    versions = asset.get('versions') or []
    if version_id:
        version = next((item for item in versions if item['id'] == version_id), None)
        if not version:
            raise NotFoundError('资产附件版本不存在')
    else:
        version = versions[0] if versions else None
    if not version:
        raise ValueError('该企业资产尚无附件版本，请先上传证书或业绩附件')
    try:
        ParseOptions(parse_method=parse_method or 'auto')
    except Exception as exc:  # noqa: BLE001 — normalize pydantic error to API 400
        raise ValueError(f'不支持的附件解析方式：{parse_method}') from exc
    options = {
        'asset_id': asset_id,
        'asset_version_id': version['id'],
        'parse_method': parse_method or 'auto',
    }
    job, created = jobs.create_asset_job(
        project_id, version['id'], KIND, options, idempotency_key, user,
    )
    if created:
        audit.record(
            actor=user,
            action='asset.parse_queued',
            object_type='enterprise_asset',
            object_id=asset_id,
            summary=f'提交资产附件解析：{asset["title"]} v{version["version"]}',
            project_id=project_id,
            detail={'job_id': job['id'], 'asset_version_id': version['id']},
        )
    return job


def execute_job(job_id: str, lease_token: str) -> bool:
    owned = jobs.owned_job(job_id, lease_token)
    if not owned or owned['status'] != 'running':
        return False
    options = json.loads(owned['options_json'])
    version_id = owned.get('asset_version_id') or options.get('asset_version_id')
    asset_id = options.get('asset_id')
    try:
        user = principal(owned['created_by'])
        with heartbeat(job_id, lease_token):
            jobs.progress(
                job_id, lease_token, 5, 'asset_verifying',
                message='正在校验资产附件原件哈希',
            )
            version = assets.get_version(version_id, user)
            asset = assets.get_asset(asset_id, user)
            if version.get('asset_id') != asset_id:
                raise ValueError('任务与资产附件版本不匹配')
            path = object_store.path(version['object_key'])
            parse_options = ParseOptions(parse_method=options.get('parse_method') or 'auto')
            stage_map = {
                'verifying_source': ('asset_verifying', '正在校验资产附件原件哈希'),
                'parsing': ('asset_parsing', '正在解析附件正文'),
                'normalizing': ('asset_normalizing', '正在整理解析结构'),
            }

            def report(percent: int, stage: str) -> None:
                mapped_stage, message = stage_map.get(stage, ('asset_parsing', '正在解析附件正文'))
                jobs.progress(
                    job_id, lease_token, max(5, min(85, int(percent))), mapped_stage, message=message,
                )

            parsed = parse_version(version, path, parse_options, progress=report)
            parsed_json = parsed.model_dump(mode='json')
            jobs.progress(
                job_id, lease_token, 90, 'asset_extracting',
                message='正在抽取证书编号、颁发机构、有效期、金额等字段',
            )
            extracted = asset_parsing_service.extract_asset_fields(parsed_json)
            confirmed = asset_parsing.list_confirmed_fields(version_id)
            chunks = asset_parsing_service.build_asset_chunks(
                asset, version, parsed_json, confirmed,
            )
            summary = {
                'asset_id': asset_id,
                'asset_version_id': version_id,
                'version': version['version'],
                'file_name': version['file_name'],
                'parser_version': parsed.parser_version,
                'parse_method': parsed.parse_method,
                'block_count': len(parsed.blocks),
                'chunk_count': len(chunks),
                'field_count': len(extracted),
                'fields': [
                    {
                        'field_key': field['field_key'],
                        'label': field['label'],
                        'value': field['value'],
                        'source_refs': field['source_refs'],
                    }
                    for field in extracted
                ],
                'warnings': parsed.warnings,
                'quality': parsed.quality,
            }
            current = jobs.owned_job(job_id, lease_token)
            if not current or current['status'] != 'running':
                return False
            jobs.progress(
                job_id, lease_token, 96, 'asset_saving',
                message='正在保存解析结果与待确认字段',
            )
            saved = jobs.complete_asset_parse(
                job_id,
                lease_token,
                asset_id=asset_id,
                asset_version_id=version_id,
                parser_version=parsed.parser_version,
                parse_method=parsed.parse_method,
                result=parsed_json,
                chunk_count=len(chunks),
                fields=extracted,
                summary=summary,
            )
            if saved:
                try:
                    audit.record(
                        actor=user,
                        action='asset.parsed',
                        object_type='enterprise_asset',
                        object_id=asset_id,
                        summary=f'解析资产附件 v{version["version"]}：{version["file_name"]}',
                        project_id=owned['project_id'],
                        detail={
                            'job_id': job_id,
                            'asset_version_id': version_id,
                            'field_count': len(extracted),
                        },
                    )
                except Exception:  # noqa: BLE001 — completion is already durable
                    pass
            return saved
    except Exception as exc:  # noqa: BLE001 — job-level failure, retryable only for transient errors
        transient = is_transient_error(exc)
        code = 'upstream_unavailable' if transient else 'asset_parse_failed'
        jobs.fail(job_id, lease_token, code, safe_error(exc), transient)
        return False