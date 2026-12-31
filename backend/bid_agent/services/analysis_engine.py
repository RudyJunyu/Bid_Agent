"""Canonical analysis orchestration shared by synchronous and streaming APIs."""
import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from bid_agent.analysis.cleaner import clean_analysis_dict
from bid_agent.analysis.structured_extraction import structured_output_enabled
from bid_agent.infrastructure.database import save_analysis_result
from bid_agent.infrastructure.llm_client import LLM_Invoke
from bid_agent.parsing.image_analysis import analyze_document_images, format_image_analysis_markdown
from bid_agent.parsing.strategy import build_parse_quality_report
from bid_agent.services.analysis_workflow import (
    _apply_local_module_fallbacks,
    _build_analysis_jobs,
    _build_global_context_async,
    _build_llm,
    _build_structured_analysis_jobs,
    _classify_exception,
    _ensure_display_markdown_fields,
    _exception_traceback_tail,
    _run_qualification_prefilter_async,
    _run_structured_job_async,
    _stream_event,
)


def _sections_context(sections) -> str:
    return "\n\n".join(f"# {section.title}\n{section.content}" for section in sections)[:12000]


async def stream_analysis(
    *,
    sections,
    llm_vendor: str = "siliconflow",
    llm_model: str | None = None,
    stream_output: bool = True,
    enable_deep_thinking: bool = False,
    llm_client: LLM_Invoke | None = None,
    image_document: str | None = None,
    image_options: dict[str, Any] | None = None,
    parse_metadata: dict[str, Any] | None = None,
    file_name: str = "edited_content.md",
    document_type: str = "招标文件",
    parse_method: str = "edited_content",
    project_id: str | None = None,
    document_version_id: str | None = None,
    source_job_id: str | None = None,
    persist: bool = True,
) -> AsyncIterator[str]:
    """Run the complete analysis once and emit the legacy NDJSON event contract."""
    current_stage = "大模型阶段"
    results = {
        "project_overview": "",
        "business_content": "",
        "technical_scoring_requirements": "",
        "qualification_compliance_requirements": "",
        "price_scoring_requirements": "",
        "database_save": {},
        "database_save_error": "",
    }
    image_task = None
    jobs = []
    try:
        llm = llm_client or _build_llm(llm_vendor, llm_model, enable_deep_thinking)
        yield _stream_event("status", field="project_overview", message="正在生成项目画像和全文章节树...")
        global_context, project_overview = await _build_global_context_async(llm, sections)
        results["project_overview"] = project_overview
        results["global_context_markdown"] = global_context
        yield _stream_event("field_done", field="project_overview", content=project_overview)

        yield _stream_event(
            "status",
            field="qualification_compliance_requirements",
            message="正在用轻量模型逐章预筛疑似资格审查和废标段落...",
        )
        prefilter_errors: list[str] = []
        qualification_hits = await _run_qualification_prefilter_async(
            sections=sections,
            llm_vendor=llm_vendor,
            llm_model=llm_model,
            on_error=prefilter_errors.append,
        )
        results["qualification_prefilter_count"] = len(qualification_hits)
        results["qualification_prefilter_error"] = prefilter_errors[0] if prefilter_errors else ""
        if prefilter_errors:
            yield _stream_event(
                "status",
                field="qualification_compliance_requirements",
                message=prefilter_errors[0],
            )
        if qualification_hits:
            yield _stream_event(
                "status",
                field="qualification_compliance_requirements",
                message=f"资格/废标预筛完成，命中 {len(qualification_hits)} 个疑似片段，已并入精提取上下文。",
            )

        if image_document:
            options = dict(image_options or {})
            image_task = asyncio.create_task(analyze_document_images(
                document=image_document,
                llm=llm,
                parse_method=parse_method,
                context=_sections_context(sections),
                **options,
            ))
            # Let the child task start before another synchronous stage can fail.
            await asyncio.sleep(0)

        queue: asyncio.Queue[tuple[str, dict]] = asyncio.Queue()

        async def run_stream_job(field: str, label: str, messages: list) -> None:
            try:
                content = ""
                stream = await llm.athink(messages, stream=stream_output)
                if hasattr(stream, "__aiter__"):
                    async for chunk in stream:
                        content += str(chunk)
                        await queue.put(("delta", {"field": field, "content": str(chunk)}))
                else:
                    content = str(stream or "")
                results[field] = content
                await queue.put(("field_done", {"field": field, "message": f"{label}提取完成", "content": content}))
            except Exception as exc:
                results[field] = f"{label}提取失败。"
                await queue.put(("module_error", {
                    "field": field,
                    "error_type": "模块提取失败",
                    "message": f"{label}提取失败：{exc}",
                    "hint": "其余模块会继续提取，请稍后重试失败模块。",
                }))
            finally:
                await queue.put(("finished", {"field": field}))

        if structured_output_enabled():
            structured_jobs = _build_structured_analysis_jobs(
                sections,
                global_context=global_context,
                qualification_prefilter_sections=qualification_hits,
            )
            results["structured_extraction"] = {}
            yield _stream_event("status", message="正在按 JSON Schema 结构化抽取四个专项模块...")

            async def run_structured(field: str, label: str, messages: list, schema: dict) -> None:
                try:
                    markdown, data = await _run_structured_job_async(llm, field, messages, schema)
                    results["structured_extraction"][field] = data
                    results[field] = markdown
                    await queue.put(("job_done", {"field": field, "content": data}))
                except Exception as exc:
                    results["structured_extraction"].pop(field, None)
                    results[field] = f"{label}提取失败。"
                    await queue.put(("module_error", {
                        "field": field,
                        "error_type": "结构化模块提取失败",
                        "message": f"{label}结构化提取失败：{exc}",
                        "hint": "该模块将使用规则回退，其余模块继续执行。",
                    }))
                finally:
                    await queue.put(("finished", {"field": field}))

            jobs = [
                (field, label, messages, run_structured(field, label, messages, schema))
                for field, label, messages, schema in structured_jobs
            ]
        else:
            jobs = [
                (field, label, messages, run_stream_job(field, label, messages))
                for field, label, messages in _build_analysis_jobs(
                    sections,
                    global_context=global_context,
                    qualification_prefilter_sections=qualification_hits,
                )
            ]

        pending = len(jobs)
        tasks = [asyncio.create_task(coro) for _, _, _, coro in jobs]
        try:
            while pending:
                event_type, payload = await queue.get()
                if event_type == "finished":
                    pending -= 1
                else:
                    yield _stream_event(event_type, **payload)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

        results = _apply_local_module_fallbacks(results, sections, qualification_hits)
        results = clean_analysis_dict(results)
        for field, label, _messages, _coro in jobs:
            if results.get(field):
                yield _stream_event("field_done", field=field, message=f"{label}清洗去重完成", content=results[field])

        image_items = []
        image_markdown = ""
        if image_task is not None:
            current_stage = "图片分析阶段"
            yield _stream_event("status", field="image_analysis", message="正在等待图片 OCR 和备注生成完成...")
            try:
                image_items = await image_task
                image_markdown = format_image_analysis_markdown(image_items)
            except Exception as exc:
                image_markdown = f"图片解析失败：{exc}"
            results["image_analysis_items"] = [item.model_dump() for item in image_items]
            results["image_analysis_markdown"] = image_markdown
        else:
            results["image_analysis_items"] = []
            results["image_analysis_markdown"] = ""

        results["sections"] = [section.model_dump() for section in sections]
        results["content_review_report"] = {}
        results["content_review_markdown"] = "内容审查尚未执行，请在前端点击“执行审查”。"
        metadata = dict(parse_metadata or {})
        results["parse_method_used"] = metadata.get("parse_method_used", parse_method)
        results["parse_method_recommended"] = metadata.get("parse_method_recommended", "")
        results["preflight_profile"] = metadata.get("preflight_profile", {})
        if metadata:
            results["parse_quality"] = build_parse_quality_report(
                sections=sections,
                parse_method_used=results["parse_method_used"],
                parse_method_recommended=results["parse_method_recommended"],
                image_count=len(results["image_analysis_items"]) or int(results["preflight_profile"].get("image_count") or 0),
                image_ocr_chars=sum(len(str(item.get("ocr_text", ""))) for item in results["image_analysis_items"]),
                preflight_profile=results["preflight_profile"],
            )
        else:
            results["parse_quality"] = {}
        _ensure_display_markdown_fields(results)

        if persist:
            current_stage = "结果落库阶段"
            try:
                results["database_save"] = await asyncio.to_thread(
                    lambda: save_analysis_result(
                        sections=results["sections"],
                        analysis=results,
                        file_name=file_name,
                        document_type=document_type,
                        parse_method=parse_method,
                        project_id=project_id,
                        document_version_id=document_version_id,
                        source_job_id=source_job_id,
                    )
                )
            except Exception as exc:
                results["database_save_error"] = str(exc)

        if image_task is not None:
            yield _stream_event(
                "image_analysis",
                message="图片解析和备注生成完成",
                content=image_markdown,
                items=results["image_analysis_items"],
                parse_quality=results["parse_quality"],
            )
        yield _stream_event("done", message="全部分析完成", result=results)
    except Exception as exc:
        error_type, message, hint = _classify_exception(exc, stage=current_stage)
        yield _stream_event(
            "error",
            error_type=error_type,
            message=message,
            hint=hint,
            traceback=_exception_traceback_tail(exc),
        )
    finally:
        if image_task is not None:
            if not image_task.done():
                image_task.cancel()
            await asyncio.gather(image_task, return_exceptions=True)


async def analyze_sections(
    **kwargs,
) -> dict[str, Any]:
    """Collect the canonical event stream for synchronous callers."""
    result = None
    error = None
    async for raw in stream_analysis(**kwargs):
        event = json.loads(raw)
        if event.get("type") == "done":
            result = event["result"]
        elif event.get("type") == "error":
            error = event
    if error:
        raise RuntimeError(error.get("message") or error.get("error_type") or "分析失败")
    if result is None:
        raise RuntimeError("分析未返回结果")
    return result


def analyze_sections_sync(**kwargs) -> dict[str, Any]:
    """Synchronous compatibility wrapper; FastAPI sync routes run in their thread pool."""
    return asyncio.run(analyze_sections(**kwargs))
