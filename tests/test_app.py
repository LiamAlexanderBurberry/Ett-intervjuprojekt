from pathlib import Path
import json
from typing import Any, Dict

from fastapi.testclient import TestClient

from app import create_app
from data_loader import DataRepository
from llm_client import GeminiClient, LLMGenerationError
from models import GeneratedContent
from report_generator import ReportGenerator


class StubLLM:
    def generate_report(self, facts: Dict[str, Any]) -> GeneratedContent:
        return GeneratedContent(
            customer_summary=[
                "1. Overall status: Review required.",
                "2. Done this week: Review the confirmed activity.",
                "3. Next week: Review the planned work.",
                "4. Risk: Review the supported risks.",
                "5. Key milestone: Review the next milestone.",
            ],
            internal_detail=["Open items need consultant review."],
            source_references=["NHK-106"],
            warnings=[],
        )


class FailingLLM:
    def generate_report(self, facts: Dict[str, Any]) -> GeneratedContent:
        raise LLMGenerationError(
            "Gemini is temporarily unavailable (UNAVAILABLE). Please retry later.",
            provider_status="UNAVAILABLE",
        )


def test_post_drafts_returns_and_saves_structured_draft(tmp_path):
    root = Path(__file__).resolve().parents[1]
    generator = ReportGenerator(DataRepository(root / "data-pack"), StubLLM())
    client = TestClient(create_app(generator, reports_dir=tmp_path))

    response = client.post("/drafts", json={"project": "nhk", "reporting_week": 39})

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ready_for_review"
    assert len(payload["customer_summary"]) == 5
    assert payload["source_references"] == ["NHK-106"]
    assert payload["customer_name"] == "Nordhavn Kommune"
    assert payload["saved_json_file"].startswith("NHK_week-39_")
    assert payload["saved_json_file"].endswith(".json")
    assert payload["saved_markdown_file"].startswith("NHK_week-39_")
    assert payload["saved_markdown_file"].endswith(".md")
    assert payload["saved_json_file"][:-5] == payload["saved_markdown_file"][:-3]

    saved_json = tmp_path / payload["saved_json_file"]
    assert saved_json.is_file()
    assert json.loads(saved_json.read_text(encoding="utf-8")) == payload

    saved_markdown = tmp_path / payload["saved_markdown_file"]
    assert saved_markdown.is_file()
    saved_content = saved_markdown.read_text(encoding="utf-8")
    assert "# Status report: Nordhavn Kommune, week 39" in saved_content
    assert "## Customer summary (draft)" in saved_content
    assert "## Internal detail (not sent to customer)" in saved_content
    assert "1. Overall status:" in saved_content
    assert "5. Key milestone:" in saved_content


def test_post_drafts_still_returns_report_if_file_save_fails(tmp_path):
    reports_path = tmp_path / "not-a-folder"
    reports_path.write_text("block directory creation", encoding="utf-8")
    root = Path(__file__).resolve().parents[1]
    generator = ReportGenerator(DataRepository(root / "data-pack"), StubLLM())
    client = TestClient(create_app(generator, reports_dir=reports_path))

    response = client.post("/drafts", json={"project": "NHK", "reporting_week": 39})

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ready_for_review"
    assert payload["saved_json_file"] == ""
    assert payload["saved_markdown_file"] == ""
    assert any("could not be saved" in warning for warning in payload["warnings"])


def test_post_drafts_returns_clear_error_for_unsupported_week():
    root = Path(__file__).resolve().parents[1]
    generator = ReportGenerator(DataRepository(root / "data-pack"), StubLLM())
    client = TestClient(create_app(generator))

    response = client.post("/drafts", json={"project": "NHK", "reporting_week": 40})

    assert response.status_code == 422
    assert response.json()["status"] == "cannot_generate"
    assert response.json()["error_code"] == "unsupported_reporting_week"


def test_post_drafts_returns_clear_error_when_gemini_key_is_missing(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("GEMINI_API_KEY", "")
    generator = ReportGenerator(DataRepository(root / "data-pack"), GeminiClient())
    client = TestClient(create_app(generator))

    response = client.post("/drafts", json={"project": "NHK", "reporting_week": 39})

    assert response.status_code == 503
    assert response.json()["status"] == "cannot_generate"
    assert response.json()["error_code"] == "llm_not_configured"


def test_gemini_client_uses_current_recommended_model():
    assert GeminiClient(api_key="test-key").model_name == "gemini-3.5-flash-lite"


def test_post_drafts_exposes_safe_gemini_status_in_error_response():
    root = Path(__file__).resolve().parents[1]
    generator = ReportGenerator(DataRepository(root / "data-pack"), FailingLLM())
    client = TestClient(create_app(generator))

    response = client.post("/drafts", json={"project": "NHK", "reporting_week": 39})

    assert response.status_code == 502
    assert response.json()["error_code"] == "llm_generation_error"
    assert "UNAVAILABLE" in response.json()["message"]
