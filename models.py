from typing import List, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class DraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project: str = Field(min_length=1, max_length=10)
    reporting_week: int = Field(ge=1, le=53)

    @field_validator("project")
    @classmethod
    def normalize_project(cls, value: str) -> str:
        return value.strip().upper()


class GeneratedContent(BaseModel):
    customer_summary: List[str] = Field(
        min_length=5,
        max_length=5,
        description=(
            "Exactly five concise, numbered lines labeled Overall status, Done this "
            "week, Next week, Risk, and Key milestone, in that order."
        ),
    )
    internal_detail: List[str] = Field(
        min_length=1,
        description="Concise internal-only bullets for the internal team.",
    )
    source_references: List[str] = Field(
        min_length=1,
        description="Source IDs verified against the loaded data.",
    )
    warnings: List[str] = Field(
        description="Missing, conflicting, stale, or unconfirmed information to review."
    )

    @field_validator("customer_summary")
    @classmethod
    def summary_lines_must_be_short_single_lines(cls, value: List[str]) -> List[str]:
        if any(
            not line.strip()
            or "\n" in line
            or "\r" in line
            or len(line) > 280
            for line in value
        ):
            raise ValueError(
                "Each customer summary item must be a non-empty line of at most 280 characters."
            )
        expected_prefixes = (
            "1. Overall status:",
            "2. Done this week:",
            "3. Next week:",
            "4. Risk:",
            "5. Key milestone:",
        )
        if any(
            not line.startswith(prefix)
            for line, prefix in zip(value, expected_prefixes)
        ):
            raise ValueError(
                "Customer summary lines must use the five numbered reference labels in order."
            )
        return value


class DraftResponse(GeneratedContent):
    status: Literal["ready_for_review"] = "ready_for_review"
    project: str
    customer_name: str
    reporting_week: int
    reporting_period: str
    information_cutoff: str
    saved_json_file: str = ""
    saved_markdown_file: str = ""


class DraftErrorResponse(BaseModel):
    status: Literal["cannot_generate"] = "cannot_generate"
    error_code: str
    message: str
