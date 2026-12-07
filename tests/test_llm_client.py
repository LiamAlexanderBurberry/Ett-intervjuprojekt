import json

from google.genai import errors
import pytest

import llm_client
from llm_client import GeminiClient, LLMGenerationError


class FakeModels:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = 0

    def generate_content(self, **kwargs):
        self.calls += 1
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        return response


class FakeClient:
    def __init__(self, models):
        self.models = models


def test_gemini_retries_once_on_temporary_unavailable(monkeypatch, tmp_path):
    models = FakeModels(
        [
            errors.ServerError(
                503,
                {"error": {"status": "UNAVAILABLE", "message": "temporary"}},
            ),
            type(
                "Response",
                (),
                {
                    "text": json.dumps(
                        {
                            "customer_summary": [
                                "1. Overall status: Review required.",
                                "2. Done this week: No confirmed update.",
                                "3. Next week: No confirmed update.",
                                "4. Risk: No risk recorded.",
                                "5. Key milestone: No confirmed update.",
                            ],
                            "internal_detail": ["detail"],
                            "source_references": ["NHK-101"],
                            "warnings": [],
                        }
                    )
                },
            )(),
        ]
    )
    monkeypatch.setattr(llm_client.genai, "Client", lambda **kwargs: FakeClient(models))
    monkeypatch.setattr(llm_client.time, "sleep", lambda _: None)
    monkeypatch.setattr(
        llm_client.Path,
        "read_text",
        lambda self, encoding: "Use only the supplied fact pack.",
    )

    report = GeminiClient(api_key="test-key").generate_report({"project": "NHK"})

    assert models.calls == 2
    assert len(report.customer_summary) == 5


def test_gemini_retries_once_on_deadline_exceeded(monkeypatch):
    models = FakeModels(
        [
            errors.ServerError(
                504,
                {"error": {"status": "DEADLINE_EXCEEDED", "message": "deadline"}},
            ),
            type(
                "Response",
                (),
                {
                    "text": json.dumps(
                        {
                            "customer_summary": [
                                "1. Overall status: Review required.",
                                "2. Done this week: No confirmed update.",
                                "3. Next week: No confirmed update.",
                                "4. Risk: No risk recorded.",
                                "5. Key milestone: No confirmed update.",
                            ],
                            "internal_detail": ["detail"],
                            "source_references": ["NHK-101"],
                            "warnings": [],
                        }
                    )
                },
            )(),
        ]
    )
    monkeypatch.setattr(llm_client.genai, "Client", lambda **kwargs: FakeClient(models))
    monkeypatch.setattr(llm_client.time, "sleep", lambda _: None)
    monkeypatch.setattr(
        llm_client.Path,
        "read_text",
        lambda self, encoding: "Use only the supplied fact pack.",
    )

    report = GeminiClient(api_key="test-key").generate_report({"project": "NHK"})

    assert models.calls == 2
    assert len(report.customer_summary) == 5


def test_gemini_client_uses_extended_timeout():
    assert GeminiClient(api_key="test-key").timeout_ms == 90000


def test_gemini_reports_provider_status_after_retry_is_exhausted(monkeypatch):
    models = FakeModels(
        [
            errors.ServerError(
                503,
                {"error": {"status": "UNAVAILABLE", "message": "temporary"}},
            ),
            errors.ServerError(
                503,
                {"error": {"status": "UNAVAILABLE", "message": "temporary"}},
            ),
        ]
    )
    monkeypatch.setattr(llm_client.genai, "Client", lambda **kwargs: FakeClient(models))
    monkeypatch.setattr(llm_client.time, "sleep", lambda _: None)
    monkeypatch.setattr(
        llm_client.Path,
        "read_text",
        lambda self, encoding: "Use only the supplied fact pack.",
    )

    with pytest.raises(LLMGenerationError, match="temporarily unavailable") as error:
        GeminiClient(api_key="test-key").generate_report({"project": "NHK"})

    assert error.value.provider_status == "UNAVAILABLE"
    assert models.calls == 2
