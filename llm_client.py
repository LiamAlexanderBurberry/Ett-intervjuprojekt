import json
import logging
import os
from pathlib import Path
import time
from typing import Any, Dict, Protocol

from google import genai
from google.genai import errors, types
import httpx

from models import GeneratedContent


logger = logging.getLogger(__name__)


class LLMConfigurationError(Exception):
    pass


class LLMGenerationError(Exception):
    def __init__(self, message: str, provider_status: str = "unknown"):
        super().__init__(message)
        self.provider_status = provider_status


def _api_error_message(status: str) -> str:
    messages = {
        "UNAVAILABLE": (
            "Gemini is temporarily unavailable (UNAVAILABLE). Please retry later."
        ),
        "DEADLINE_EXCEEDED": (
            "Gemini took too long to respond (DEADLINE_EXCEEDED). "
            "A retry was attempted; please try again later."
        ),
        "RESOURCE_EXHAUSTED": (
            "Gemini request quota or rate limit was reached (RESOURCE_EXHAUSTED). "
            "Check your Google AI quota and retry later."
        ),
        "UNAUTHENTICATED": (
            "Gemini rejected the API credentials (UNAUTHENTICATED). "
            "Check GEMINI_API_KEY."
        ),
        "PERMISSION_DENIED": (
            "Gemini denied access (PERMISSION_DENIED). Check API key permissions "
            "and model access."
        ),
        "NOT_FOUND": (
            "The configured Gemini model was not found (NOT_FOUND). "
            "Check the model name and availability."
        ),
        "INVALID_ARGUMENT": (
            "Gemini rejected the request (INVALID_ARGUMENT). Check the model "
            "configuration and generated response schema."
        ),
    }
    return messages.get(
        status,
        "Gemini could not generate a draft ({}). Please retry later.".format(status),
    )


class LLMClient(Protocol):
    def generate_report(self, facts: Dict[str, Any]) -> GeneratedContent:
        ...

# Implementation of the LLMClient interface using the Gemini API for generating reports based on provided facts.
class GeminiClient:
    def __init__(self, api_key: str = "", model_name: str = "gemini-3.5-flash"):
        self.api_key = api_key or os.getenv("GEMINI_API_KEY", "")
        self.model_name = model_name
        self.timeout_ms = 90000

    def generate_report(self, facts: Dict[str, Any]) -> GeneratedContent:
        if not self.api_key:
            raise LLMConfigurationError(
                "GEMINI_API_KEY is not configured; no draft was generated."
            )

        try:
            prompt_template = (
                Path(__file__).resolve().parent / "prompts" / "status_report.txt"
            ).read_text(encoding="utf-8")
        except OSError as exc:
            raise LLMGenerationError(
                "The report-generation prompt could not be read."
            ) from exc

        client = genai.Client(
            api_key=self.api_key,
            http_options=types.HttpOptions(timeout=self.timeout_ms),
        )
        prompt = "{}\n\nFACT PACK:\n{}".format(
            prompt_template,
            json.dumps(facts, ensure_ascii=False, indent=2),
        )

        for attempt in range(2):
            try:
                response = client.models.generate_content(
                    model=self.model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=GeneratedContent,
                    ),
                )
                break
            except errors.APIError as exc:
                status = str(getattr(exc, "status", "unknown")).upper()
                if status in ("UNAVAILABLE", "DEADLINE_EXCEEDED") and attempt == 0:
                    logger.warning(
                        "Gemini returned %s; retrying once after a short delay.",
                        status,
                    )
                    time.sleep(2)
                    continue
                logger.error("Gemini request failed (provider_status=%s).", status)
                raise LLMGenerationError(
                    _api_error_message(status), provider_status=status
                ) from exc
            except (httpx.RequestError, TimeoutError) as exc:
                logger.error(
                    "Gemini transport request failed (%s).", type(exc).__name__
                )
                raise LLMGenerationError(
                    "Gemini could not be reached. Check the network connection and retry.",
                    provider_status="transport_error",
                ) from exc

        if not response.text:
            raise LLMGenerationError("Gemini returned an empty response.")
        try:
            return GeneratedContent.model_validate_json(response.text)
        except ValueError as exc:
            raise LLMGenerationError(
                "Gemini returned content that did not match the report schema."
            ) from exc
