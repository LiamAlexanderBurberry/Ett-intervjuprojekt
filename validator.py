import calendar
import re
from datetime import date
from typing import Iterable, Set, Tuple

from pydantic import ValidationError

from models import GeneratedContent


class ModelOutputError(Exception):
    pass


_INTERNAL_CUSTOMER_LANGUAGE = re.compile(
    r"\b(?:"
    r"jira recorded|jira status change|internal review|consultant review|"
    r"validation process|validation procedure|unverified meeting notes?|"
    r"note processing|export cutoff|information cutoff"
    r")\b",
    re.IGNORECASE,
)

# Helper function to extract dates from text, returning a set of valid date objects and a set of ambiguous date strings that lack a verifiable year.
def _generated_dates(text: str) -> Tuple[Set[date], Set[str]]:
    dates: Set[date] = set()
    ambiguous: Set[str] = set()
    for match in re.finditer(r"\b\d{4}-\d{2}-\d{2}\b", text):
        try:
            dates.add(date.fromisoformat(match.group()))
        except ValueError:
            ambiguous.add(match.group())

    month_names = "|".join(
        re.escape(name)
        for month in range(1, 13)
        for name in (calendar.month_name[month], calendar.month_abbr[month])
    )
    pattern = re.compile(
        r"\b(?:(?P<day>\d{1,2})(?:st|nd|rd|th)?\s+(?P<month>" + month_names
        + r")(?:\s+(?P<year>\d{4}))?|(?P<month_first>" + month_names
        + r")\s+(?P<day_first>\d{1,2})(?:,\s*(?P<year_first>\d{4}))?)\b",
        re.IGNORECASE,
    )
    month_numbers = {
        calendar.month_name[month].lower(): month for month in range(1, 13)
    }
    month_numbers.update(
        {calendar.month_abbr[month].lower(): month for month in range(1, 13)}
    )
    for match in pattern.finditer(text):
        source_text = match.group()
        month_name = match.group("month") or match.group("month_first")
        day_number = int(match.group("day") or match.group("day_first"))
        year_value = match.group("year") or match.group("year_first")
        if not year_value:
            ambiguous.add(source_text)
            continue
        try:
            dates.add(
                date(int(year_value), month_numbers[month_name.lower()], day_number)
            )
        except ValueError:
            ambiguous.add(source_text)
    return dates, ambiguous

# Validates the generated content from the LLM, checking for valid source references, prohibited customer names, and supported dates, raising a ModelOutputError if any validation fails.
def validate_generated_content(
    content: GeneratedContent,
    valid_references: Iterable[str],
    prohibited_customer_names: Iterable[str] = (),
    supported_dates: Iterable[str] = (),
    customer_supported_dates: Iterable[str] = (),
) -> GeneratedContent:
    try:
        validated = GeneratedContent.model_validate(content.model_dump())
    except ValidationError as exc:
        raise ModelOutputError("The model returned an invalid report structure.") from exc

    allowed: Set[str] = set(valid_references)
    supplied = set(validated.source_references)
    invalid = supplied - allowed
    if invalid:
        raise ModelOutputError(
            "The model cited source references that were not present in the loaded data."
        )

    supported = {date.fromisoformat(value) for value in supported_dates}
    generated_dates: Set[date] = set()
    ambiguous_dates: Set[str] = set()
    customer_dates, customer_ambiguous_dates = _generated_dates(
        "\n".join(validated.customer_summary)
    )
    customer_unsupported_dates = customer_dates - {
        date.fromisoformat(value) for value in customer_supported_dates
    }
    generated_dates, ambiguous_dates = _generated_dates(
        "\n".join(validated.internal_detail + validated.warnings)
    )
    unsupported_dates = generated_dates - supported
    if (
        unsupported_dates
        or ambiguous_dates
        or customer_unsupported_dates
        or customer_ambiguous_dates
    ):
        rejected_dates = sorted(
            [item.isoformat() for item in unsupported_dates | customer_unsupported_dates]
            + list(ambiguous_dates | customer_ambiguous_dates)
        )
        raise ModelOutputError(
            "The generated report contains dates that are unsupported or lack a "
            "verifiable year ({}); review the date claims before generating a draft."
            .format(", ".join(rejected_dates))
        )

    for name in prohibited_customer_names:
        if not name.strip():
            continue
        pattern = r"(?<!\w){}(?!\w)".format(re.escape(name.strip()))
        if any(re.search(pattern, line, flags=re.IGNORECASE) for line in validated.customer_summary):
            raise ModelOutputError(
                "The customer summary includes an internal staff name and was rejected."
            )

    internal_language_match = next(
        (
            match.group(0)
            for line in validated.customer_summary
            for match in [_INTERNAL_CUSTOMER_LANGUAGE.search(line)]
            if match
        ),
        None,
    )
    if internal_language_match:
        raise ModelOutputError(
            "The customer summary includes internal processing or technical "
            "language ({}) and was rejected.".format(internal_language_match)
        )

    for line in validated.customer_summary:
        if not line.strip():
            raise ModelOutputError("The model returned an empty customer-summary line.")
    for item in validated.internal_detail:
        if not item.strip():
            raise ModelOutputError("The model returned an empty internal-detail item.")
    return validated
