"""Document parsing adapter and public analysis result contract."""
from pathlib import Path
from typing import List, Optional

from pydantic import BaseModel, Field

from bid_agent.parsing.document_parser import BidDocumentSection, parse_bid_document
from bid_agent.parsing.strategy import inspect_document_profile, resolve_parse_method


class BidAnalysisResult(BaseModel):
    sections: List[BidDocumentSection] = Field(description="Parsed document sections.")
    project_overview: str = Field(description="LLM extracted project overview.")
    business_content: str = Field(default="", description="LLM extracted business content.")
    technical_scoring_requirements: str = Field(description="LLM extracted technical requirements.")
    qualification_compliance_requirements: str = Field(description="Qualification and rejection requirements.")
    price_scoring_requirements: str = Field(description="LLM extracted scoring requirements.")
    image_analysis_markdown: str = Field(default="", description="OCR and notes for document images.")
    image_analysis_items: List[dict] = Field(default_factory=list, description="Structured image analysis items.")
    parse_method_used: str = Field(default="", description="Actual parser used.")
    parse_method_recommended: str = Field(default="", description="Recommended parser.")
    parse_quality: dict = Field(default_factory=dict, description="Parse quality metrics.")
    content_review_markdown: str = Field(default="", description="Content review report.")
    content_review_report: dict = Field(default_factory=dict, description="Structured content review report.")
    global_context_markdown: str = Field(default="", description="Project profile and section tree context.")
    qualification_prefilter_count: int = Field(default=0, description="Number of qualification prefilter hits.")
    structured_extraction: dict = Field(default_factory=dict, description="Structured extraction payloads by module.")
    database_save: dict = Field(default_factory=dict, description="Persisted project linkage and index status.")
    database_save_error: str = Field(default="", description="Non-fatal persistence error; empty on success.")


def analyze_bid_document(
    document: str,
    output_dir: Optional[str] = None,
    model_version: str = "vlm",
    language: str = "ch",
    is_ocr: bool = False,
    enable_formula: bool = True,
    enable_table: bool = True,
    page_ranges: Optional[str] = None,
    poll_interval: int = 5,
    timeout: int = 600,
    parse_method: str = "mineru_vlm",
    llm_vendor: str = "siliconflow",
    llm_model: Optional[str] = None,
    stream_output: bool = True,
    enable_deep_thinking: bool = False,
    llm_client=None,
    project_id: Optional[str] = None,
    document_version_id: Optional[str] = None,
    source_job_id: Optional[str] = None,
) -> BidAnalysisResult:
    """Parse a document, then delegate all analysis behavior to the canonical engine."""
    preflight_profile = inspect_document_profile(document)
    parse_method_used, _ = resolve_parse_method(document, parse_method)
    parse_method_recommended = preflight_profile.get("recommended_parse_method", parse_method_used)
    sections = parse_bid_document(
        document=document,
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

    # Imported lazily to keep the public result model independent of orchestration imports.
    from bid_agent.services.analysis_engine import analyze_sections_sync

    result = analyze_sections_sync(
        sections=sections,
        llm_vendor=llm_vendor,
        llm_model=llm_model,
        stream_output=stream_output,
        enable_deep_thinking=enable_deep_thinking,
        llm_client=llm_client,
        image_document=document,
        image_options={
            "model_version": model_version,
            "language": language,
            "is_ocr": is_ocr,
            "enable_formula": enable_formula,
            "enable_table": enable_table,
            "page_ranges": page_ranges,
        },
        parse_metadata={
            "parse_method_used": parse_method_used,
            "parse_method_recommended": parse_method_recommended,
            "preflight_profile": preflight_profile,
        },
        file_name=Path(document).name,
        parse_method=parse_method_used,
        project_id=project_id,
        document_version_id=document_version_id,
        source_job_id=source_job_id,
    )
    return BidAnalysisResult(**result)
