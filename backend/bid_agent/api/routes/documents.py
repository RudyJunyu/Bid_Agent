"""HTTP adapters for parsing, analysis and review; business orchestration lives in services."""
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import AsyncIterator, Optional

from fastapi import APIRouter, File, Form, UploadFile
from fastapi.responses import StreamingResponse

from bid_agent.analysis.service import analyze_bid_document
from bid_agent.api.uploads import read_upload, read_upload_async, validate_output_dir
from bid_agent.parsing.document_parser import parse_bid_document, split_bid_markdown_sections
from bid_agent.parsing.strategy import (
    build_parse_quality_report,
    count_docx_images,
    inspect_document_profile,
    resolve_parse_method,
)
from bid_agent.review.content_review import build_content_review
from bid_agent.schemas.requests import (
    AnalyzeContentRequest,
    AnalyzeDocumentResponse,
    ContentReviewRequest,
    ContentReviewResponse,
    ParseDocumentRequest,
    ParseDocumentResponse,
)
from bid_agent.services.analysis_engine import analyze_sections_sync, stream_analysis
from bid_agent.services.analysis_workflow import (
    _build_content_review_llm_messages,
    _build_llm,
    _classify_exception,
    _exception_traceback_tail,
    _raise_api_error,
    _sections_to_markdown_for_review,
    _stream_event,
)

router = APIRouter(tags=["documents"])


def _parse_quality(sections, profile, parse_method_used: str, document: str) -> dict:
    recommended = profile.get("recommended_parse_method", parse_method_used)
    return build_parse_quality_report(
        sections=sections,
        parse_method_used=parse_method_used,
        parse_method_recommended=recommended,
        image_count=int(profile.get("image_count") or count_docx_images(Path(document))),
        preflight_profile=profile,
    )


@router.post("/bid-documents/parse", response_model=ParseDocumentResponse)
def parse_document(request: ParseDocumentRequest) -> ParseDocumentResponse:
    try:
        profile = inspect_document_profile(request.document)
        parse_method_used, _ = resolve_parse_method(request.document, request.parse_method)
        sections = parse_bid_document(
            document=request.document,
            output_dir=request.output_dir,
            parse_method=parse_method_used,
            model_version=request.model_version,
            language=request.language,
            is_ocr=request.is_ocr,
            enable_formula=request.enable_formula,
            enable_table=request.enable_table,
            page_ranges=request.page_ranges,
            poll_interval=request.poll_interval,
            timeout=request.timeout,
        )
        return ParseDocumentResponse(
            sections=sections,
            parse_method_used=parse_method_used,
            parse_method_recommended=profile.get("recommended_parse_method", parse_method_used),
            parse_quality=_parse_quality(sections, profile, parse_method_used, request.document),
        )
    except Exception as exc:
        _raise_api_error(exc)


@router.post("/bid-documents/upload", response_model=ParseDocumentResponse)
def upload_document(
    file: UploadFile = File(...),
    output_dir: Optional[str] = Form(default=None),
    parse_method: str = Form(default="mineru_vlm"),
    model_version: str = Form(default="vlm"),
    llm_vendor: str = Form(default="siliconflow"),
    llm_model: Optional[str] = Form(default=None),
    language: str = Form(default="ch"),
    is_ocr: Optional[bool] = Form(default=None),
    enable_formula: bool = Form(default=True),
    enable_table: bool = Form(default=True),
    page_ranges: Optional[str] = Form(default=None),
    poll_interval: int = Form(default=5),
    timeout: int = Form(default=600),
) -> ParseDocumentResponse:
    validate_output_dir(output_dir)
    suffix = Path(file.filename or "document").suffix
    with TemporaryDirectory() as temp_dir:
        temp_path = Path(temp_dir) / f"upload{suffix}"
        temp_path.write_bytes(read_upload(file))
        try:
            profile = inspect_document_profile(str(temp_path))
            parse_method_used, _ = resolve_parse_method(str(temp_path), parse_method)
            sections = parse_bid_document(
                document=str(temp_path),
                output_dir=output_dir,
                parse_method=parse_method_used,
                model_version=model_version,
                language=language,
                is_ocr=is_ocr,
                enable_formula=enable_formula,
                enable_table=enable_table,
                page_ranges=page_ranges,
                poll_interval=poll_interval,
                timeout=timeout,
            )
            return ParseDocumentResponse(
                sections=sections,
                parse_method_used=parse_method_used,
                parse_method_recommended=profile.get("recommended_parse_method", parse_method_used),
                parse_quality=_parse_quality(sections, profile, parse_method_used, str(temp_path)),
            )
        except Exception as exc:
            _raise_api_error(exc)


@router.post("/bid-documents/analyze", response_model=AnalyzeDocumentResponse)
def analyze_document(request: ParseDocumentRequest) -> AnalyzeDocumentResponse:
    try:
        result = analyze_bid_document(
            document=request.document,
            output_dir=request.output_dir,
            parse_method=request.parse_method,
            model_version=request.model_version,
            llm_vendor=request.llm_vendor,
            llm_model=request.llm_model,
            stream_output=request.stream_output,
            enable_deep_thinking=request.enable_deep_thinking,
            language=request.language,
            is_ocr=request.is_ocr,
            enable_formula=request.enable_formula,
            enable_table=request.enable_table,
            page_ranges=request.page_ranges,
            poll_interval=request.poll_interval,
            timeout=request.timeout,
        )
        return AnalyzeDocumentResponse(**result.model_dump())
    except Exception as exc:
        _raise_api_error(exc)


@router.post("/bid-documents/analyze-content", response_model=AnalyzeDocumentResponse)
def analyze_edited_content(request: AnalyzeContentRequest) -> AnalyzeDocumentResponse:
    try:
        sections = split_bid_markdown_sections(request.file_content)
        result = analyze_sections_sync(
            sections=sections,
            llm_vendor=request.llm_vendor,
            llm_model=request.llm_model,
            stream_output=request.stream_output,
            enable_deep_thinking=request.enable_deep_thinking,
            project_id=request.project_id,
            document_version_id=request.document_version_id,
            source_job_id=request.source_job_id,
        )
        return AnalyzeDocumentResponse(**result)
    except Exception as exc:
        _raise_api_error(exc)


@router.post("/bid-documents/content-review", response_model=ContentReviewResponse)
def review_extracted_content(request: ContentReviewRequest) -> ContentReviewResponse:
    try:
        sections = request.sections or split_bid_markdown_sections(request.file_content)
        report = build_content_review(sections=sections, extracted=request.extracted)
        if request.llm_model:
            try:
                llm = _build_llm(
                    llm_vendor=request.llm_vendor,
                    llm_model=request.llm_model,
                    enable_deep_thinking=request.enable_deep_thinking,
                )
                llm_review = llm.think(
                    _build_content_review_llm_messages(
                        source_text=request.file_content or _sections_to_markdown_for_review(sections),
                        extracted=request.extracted,
                        regex_report=report.get("markdown", ""),
                    ),
                    stream=False,
                )
                if llm_review:
                    report["llm_review_markdown"] = llm_review
                    report["markdown"] = "\n\n".join([
                        report.get("markdown", ""), "## 大模型深度审查", "", llm_review.strip(),
                    ]).strip()
            except Exception as llm_exc:
                error_type, message, hint = _classify_exception(llm_exc, stage="内容审查大模型复核")
                report["llm_review_error"] = {"type": error_type, "message": message, "hint": hint}
                report["markdown"] = "\n\n".join([
                    report.get("markdown", ""), "## 大模型深度审查", "",
                    "大模型深度审查失败，但正则审查报告已生成。", "",
                    f"- 错误类型：{error_type}", f"- 错误信息：{message}", f"- 排查建议：{hint}",
                ]).strip()
        return ContentReviewResponse(
            content_review_markdown=report.get("markdown", ""),
            content_review_report=report,
        )
    except Exception as exc:
        _raise_api_error(exc)


@router.post("/bid-documents/upload-analyze", response_model=AnalyzeDocumentResponse)
def upload_and_analyze_document(
    file: UploadFile = File(...),
    output_dir: Optional[str] = Form(default=None),
    parse_method: str = Form(default="mineru_vlm"),
    model_version: str = Form(default="vlm"),
    llm_vendor: str = Form(default="siliconflow"),
    llm_model: Optional[str] = Form(default=None),
    stream_output: bool = Form(default=True),
    enable_deep_thinking: bool = Form(default=False),
    language: str = Form(default="ch"),
    is_ocr: Optional[bool] = Form(default=None),
    enable_formula: bool = Form(default=True),
    enable_table: bool = Form(default=True),
    page_ranges: Optional[str] = Form(default=None),
    poll_interval: int = Form(default=5),
    timeout: int = Form(default=600),
    project_id: Optional[str] = Form(default=None),
    document_version_id: Optional[str] = Form(default=None),
    source_job_id: Optional[str] = Form(default=None),
) -> AnalyzeDocumentResponse:
    validate_output_dir(output_dir)
    suffix = Path(file.filename or "document").suffix
    with TemporaryDirectory() as temp_dir:
        temp_path = Path(temp_dir) / f"upload{suffix}"
        temp_path.write_bytes(read_upload(file))
        try:
            parse_method_used, _ = resolve_parse_method(str(temp_path), parse_method)
            result = analyze_bid_document(
                document=str(temp_path),
                output_dir=output_dir,
                parse_method=parse_method_used,
                model_version=model_version,
                llm_vendor=llm_vendor,
                llm_model=llm_model,
                stream_output=stream_output,
                enable_deep_thinking=enable_deep_thinking,
                language=language,
                is_ocr=is_ocr,
                enable_formula=enable_formula,
                enable_table=enable_table,
                page_ranges=page_ranges,
                poll_interval=poll_interval,
                timeout=timeout,
                project_id=project_id,
                document_version_id=document_version_id,
                source_job_id=source_job_id,
            )
            return AnalyzeDocumentResponse(**result.model_dump())
        except Exception as exc:
            _raise_api_error(exc)


@router.post("/bid-documents/upload-analyze-stream")
async def upload_and_analyze_document_stream(
    file: UploadFile = File(...),
    output_dir: Optional[str] = Form(default=None),
    parse_method: str = Form(default="mineru_vlm"),
    model_version: str = Form(default="vlm"),
    llm_vendor: str = Form(default="siliconflow"),
    llm_model: Optional[str] = Form(default=None),
    enable_deep_thinking: bool = Form(default=False),
    language: str = Form(default="ch"),
    is_ocr: Optional[bool] = Form(default=None),
    enable_formula: bool = Form(default=True),
    enable_table: bool = Form(default=True),
    page_ranges: Optional[str] = Form(default=None),
    poll_interval: int = Form(default=5),
    timeout: int = Form(default=600),
    project_id: Optional[str] = Form(default=None),
    document_version_id: Optional[str] = Form(default=None),
    source_job_id: Optional[str] = Form(default=None),
) -> StreamingResponse:
    validate_output_dir(output_dir)
    filename = file.filename or "document"
    suffix = Path(filename).suffix
    file_bytes = await read_upload_async(file)
    temp_dir = TemporaryDirectory()
    temp_path = Path(temp_dir.name) / f"upload{suffix}"

    async def event_generator() -> AsyncIterator[str]:
        try:
            yield _stream_event("status", message="文件已上传，正在解析招标文件...")
            await asyncio.to_thread(temp_path.write_bytes, file_bytes)
            profile = await asyncio.to_thread(inspect_document_profile, str(temp_path))
            parse_method_used, _ = resolve_parse_method(str(temp_path), parse_method)
            sections = await asyncio.to_thread(lambda: parse_bid_document(
                document=str(temp_path), output_dir=output_dir, parse_method=parse_method_used,
                model_version=model_version, language=language, is_ocr=is_ocr,
                enable_formula=enable_formula, enable_table=enable_table,
                page_ranges=page_ranges, poll_interval=poll_interval, timeout=timeout,
            ))
            recommended = profile.get("recommended_parse_method", parse_method_used)
            yield _stream_event(
                "parsed",
                message=f"文件解析完成，共识别 {len(sections)} 个章节，开始调用大模型...",
                sections=[section.model_dump() for section in sections],
                parse_method_used=parse_method_used,
                parse_method_recommended=recommended,
                preflight_profile=profile,
            )
            async for event in stream_analysis(
                sections=sections,
                llm_vendor=llm_vendor,
                llm_model=llm_model,
                enable_deep_thinking=enable_deep_thinking,
                image_document=str(temp_path),
                image_options={
                    "model_version": model_version, "language": language, "is_ocr": is_ocr,
                    "enable_formula": enable_formula, "enable_table": enable_table, "page_ranges": page_ranges,
                },
                parse_metadata={
                    "parse_method_used": parse_method_used,
                    "parse_method_recommended": recommended,
                    "preflight_profile": profile,
                },
                file_name=filename,
                parse_method=parse_method_used,
                project_id=project_id,
                document_version_id=document_version_id,
                source_job_id=source_job_id,
            ):
                yield event
        except Exception as exc:
            error_type, message, hint = _classify_exception(exc, stage="解析阶段")
            yield _stream_event(
                "error", error_type=error_type, message=message, hint=hint,
                traceback=_exception_traceback_tail(exc),
            )
        finally:
            await asyncio.to_thread(temp_dir.cleanup)

    return StreamingResponse(event_generator(), media_type="application/x-ndjson; charset=utf-8")


@router.post("/bid-documents/analyze-content-stream")
async def analyze_edited_content_stream(request: AnalyzeContentRequest) -> StreamingResponse:
    async def event_generator() -> AsyncIterator[str]:
        try:
            sections = await asyncio.to_thread(split_bid_markdown_sections, request.file_content)
            async for event in stream_analysis(
                sections=sections,
                llm_vendor=request.llm_vendor,
                llm_model=request.llm_model,
                enable_deep_thinking=request.enable_deep_thinking,
                project_id=request.project_id,
                document_version_id=request.document_version_id,
                source_job_id=request.source_job_id,
            ):
                yield event
        except Exception as exc:
            error_type, message, hint = _classify_exception(exc, stage="大模型阶段")
            yield _stream_event(
                "error", error_type=error_type, message=message, hint=hint,
                traceback=_exception_traceback_tail(exc),
            )

    return StreamingResponse(event_generator(), media_type="application/x-ndjson; charset=utf-8")
