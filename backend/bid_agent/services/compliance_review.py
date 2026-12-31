"""Orchestrate compliance checks and persist review runs."""
from __future__ import annotations

import os

from bid_agent.compliance import CHECKER_VERSION, run_checks
from bid_agent.compliance.types import CheckContext
from bid_agent.core.identity import Principal
from bid_agent.infrastructure.llm_client import LLM_Invoke
from bid_agent.repositories import assets, bids, requirements as requirement_repo, responses, reviews, stages


def create_review_run(
    project_id: str,
    user: Principal,
    *,
    bid_version_id: str | None = None,
    document_version_id: str | None = None,
    use_llm: bool = False,
) -> dict:
    stages.ensure_project_exists(project_id, user)
    bid = None
    sections: list[dict] = []
    outline_markdown = ''
    matrix_rows: list[dict] = []
    linked_assets = assets.list_for_project(project_id, user, usable_only=False)
    version_id = document_version_id
    if bid_version_id:
        bid = bids.get_bid_version(bid_version_id, user)
        if bid['project_id'] != project_id:
            raise ValueError('标书版本不属于当前项目')
        sections = bid.get('sections') or []
        outline_markdown = bid.get('outline_markdown') or ''
        bid_doc_version = bid.get('document_version_id')
        if version_id and bid_doc_version and version_id != bid_doc_version:
            raise ValueError(
                '审查文档版本与标书绑定的招标文件版本不一致：'
                '请使用标书关联的招标文件版本发起审查'
            )
        version_id = bid_doc_version or version_id
        matrix_rows = responses.list_for_bid(bid_version_id, user, include_orphans=False)

    items: list[dict] = []
    if version_id:
        # Review the same active requirement set hashed by approval/export and
        # checked by star gates (not every historical extractor batch at once).
        extractor = requirement_repo.latest_extractor_version(version_id, user)
        items = requirement_repo.list_for_version(
            version_id, user, extractor_version=extractor,
        )

    bid_text = '\n'.join(
        f"{section.get('title') or ''}\n{section.get('body_markdown') or ''}"
        for section in sections
    )
    llm = None
    if use_llm:
        if not os.getenv('LLM_API_KEY'):
            raise ValueError('未配置 LLM_API_KEY，无法启用 LLM 辅助审查')
        llm = LLM_Invoke()

    ctx = CheckContext(
        project_id=project_id,
        requirements=items,
        bid_sections=sections,
        response_matrix=matrix_rows,
        linked_assets=linked_assets,
        outline_markdown=outline_markdown,
        bid_text=bid_text,
        score_coverage=(bid or {}).get('score_coverage') or {},
        use_llm=use_llm,
        llm=llm,
    )
    findings, summary = run_checks(ctx)
    return reviews.create_run(
        project_id,
        user,
        checker_version=CHECKER_VERSION,
        summary=summary,
        findings=[item.as_dict() for item in findings],
        bid_version_id=bid_version_id,
        document_version_id=version_id,
    )
