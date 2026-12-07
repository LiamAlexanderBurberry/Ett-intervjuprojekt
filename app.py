import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
from fastapi import FastAPI

from data_loader import DataRepository, DataLoadError, UnknownProjectError
from llm_client import GeminiClient, LLMConfigurationError, LLMGenerationError
from models import DraftErrorResponse, DraftRequest, DraftResponse
from report_generator import (
    ReportGenerator,
    UnsupportedReportingWeek,
)
from validator import ModelOutputError


ROOT_DIR = Path(__file__).resolve().parent
load_dotenv(ROOT_DIR / ".env")
logger = logging.getLogger(__name__)

#Converts a DraftResponse object into a Markdown-formatted string for saving to a file.
def _render_markdown_report(draft: DraftResponse) -> str:
    summary = "\n".join(draft.customer_summary)
    internal_detail = "\n".join(
        item if item.lstrip().startswith("- ") else "- {}".format(item)
        for item in draft.internal_detail
    )
    source_references = "\n".join(
        "- {}".format(reference) for reference in draft.source_references
    )
    warnings = (
        "\n".join("- {}".format(warning) for warning in draft.warnings)
        or "- None recorded."
    )
    return (
        "# Status report: {}, week {}\n\n"
        "**Reporting period:** {}  \n"
        "**Information cutoff:** {}  \n"
        "**Status:** Draft for consultant review; not sent\n\n"
        "## Customer summary (draft)\n\n"
        "{}\n\n"
        "## Internal detail (not sent to customer)\n\n"
        "{}\n\n"
        "## Source references\n\n"
        "{}\n\n"
        "## Warnings for consultant review\n\n"
        "{}\n"
    ).format(
        draft.customer_name,
        draft.reporting_week,
        draft.reporting_period,
        draft.information_cutoff,
        summary,
        internal_detail,
        source_references,
        warnings,
    )

# Creates and configures the FastAPI application instance.
def create_app(
    generator: Optional[ReportGenerator] = None,
    reports_dir: Optional[Path] = None,
) -> FastAPI:
    application = FastAPI(
        title="Weekly Status Drafts",
        description="Creates draft status reports for consultant review; never sends them.",
    )
    application.state.report_generator = generator or ReportGenerator(
        DataRepository(Path(os.getenv("DATA_DIR", str(ROOT_DIR / "data-pack")))),
        GeminiClient(),
    )
    application.state.reports_dir = reports_dir or Path(
        os.getenv("GENERATED_REPORTS_DIR", str(ROOT_DIR / "generated_reports"))
    )

# Registers exception handlers for various custom exceptions that may occur during report generation.
    @application.exception_handler(UnknownProjectError)
    async def unknown_project_handler(_, exc: UnknownProjectError):
        return _error_response(404, "unknown_project", str(exc))

    @application.exception_handler(UnsupportedReportingWeek)
    async def unsupported_week_handler(_, exc: UnsupportedReportingWeek):
        return _error_response(422, "unsupported_reporting_week", str(exc))

    @application.exception_handler(DataLoadError)
    async def data_error_handler(_, exc: DataLoadError):
        logger.error("Source data error: %s", exc)
        return _error_response(503, "source_data_error", str(exc))

    @application.exception_handler(LLMConfigurationError)
    async def configuration_error_handler(_, exc: LLMConfigurationError):
        return _error_response(503, "llm_not_configured", str(exc))

    @application.exception_handler(LLMGenerationError)
    async def llm_error_handler(_, exc: LLMGenerationError):
        logger.error(
            "Draft generation failed (provider_status=%s): %s",
            exc.provider_status,
            exc,
        )
        return _error_response(502, "llm_generation_error", str(exc))

    @application.exception_handler(ModelOutputError)
    async def model_output_error_handler(_, exc: ModelOutputError):
        logger.error("Model output validation failed: %s", exc)
        return _error_response(502, "invalid_model_output", str(exc))

    @application.post(
        "/drafts",
        response_model=DraftResponse,
        responses={
            404: {"model": DraftErrorResponse},
            422: {"model": DraftErrorResponse},
            502: {"model": DraftErrorResponse},
            503: {"model": DraftErrorResponse},
        },
    )
    # Defines the endpoint for creating a draft report based on the provided request data.
    def create_draft(request: DraftRequest) -> DraftResponse:
        draft = application.state.report_generator.generate(request)
        file_stem = "{}_week-{}_{}".format(
            draft.project,
            draft.reporting_week,
            datetime.now().strftime("%Y%m%d-%H%M%S-%f"),
        )
        json_filename = file_stem + ".json"
        markdown_filename = file_stem + ".md"
        draft = draft.model_copy(
            update={
                "saved_json_file": json_filename,
                "saved_markdown_file": markdown_filename,
            }
        )
        reports_dir = application.state.reports_dir
        try:
            reports_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            logger.exception("Generated reports directory could not be created: %s", reports_dir)
            draft = draft.model_copy(
                update={
                    "saved_json_file": "",
                    "saved_markdown_file": "",
                    "warnings": draft.warnings
                    + [
                        "The draft was generated but its files could not be saved "
                        "because the reports folder could not be created."
                    ],
                }
            )
            return draft

        markdown_path = reports_dir / markdown_filename
        try:
            markdown_path.write_text(_render_markdown_report(draft), encoding="utf-8")
        except OSError:
            logger.exception("Generated Markdown draft could not be saved to %s", markdown_path)
            draft = draft.model_copy(
                update={
                    "saved_markdown_file": "",
                    "warnings": draft.warnings
                    + ["The Markdown version could not be saved to the reports folder."],
                }
            )

        json_path = reports_dir / json_filename
        try:
            json_path.write_text(draft.model_dump_json(indent=2) + "\n", encoding="utf-8")
        except OSError:
            logger.exception("Generated JSON draft could not be saved to %s", json_path)
            draft = draft.model_copy(
                update={
                    "saved_json_file": "",
                    "warnings": draft.warnings
                    + ["The structured JSON version could not be saved to the reports folder."],
                }
            )
        return draft

    return application

# Helper function to create a standardized error response in JSON format.
def _error_response(status_code: int, error_code: str, message: str):
    from fastapi.responses import JSONResponse

    return JSONResponse(
        status_code=status_code,
        content=DraftErrorResponse(error_code=error_code, message=message).model_dump(),
    )


app = create_app()
