import calendar
import json
import re
from datetime import date, datetime, time, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple

from data_loader import (
    DataLoadError,
    DataRepository,
    ProjectBundle,
)
from llm_client import LLMClient
from models import DraftRequest, DraftResponse, GeneratedContent
from validator import ModelOutputError, validate_generated_content


class UnsupportedReportingWeek(Exception):
    pass

# Function to determine the reporting period (Monday to Friday) for a given reporting week, raising an exception if the week is unsupported.
def _reporting_period(reporting_week: int) -> Tuple[date, date]:
    if reporting_week != 39:
        raise UnsupportedReportingWeek(
            "Only reporting week 39 of 2026 is available in the supplied data."
        )
    monday = date.fromisocalendar(2026, reporting_week, 1)
    friday = date.fromisocalendar(2026, reporting_week, 5)
    return monday, friday

# Function to calculate the next reporting period (Monday to Friday) based on the current reporting period, returning the start and end dates of the next week.
def _next_reporting_period(
    current_monday: date, current_friday: date
) -> Tuple[date, date]:
    next_monday = current_monday + timedelta(days=7)
    return next_monday, current_friday + timedelta(days=7)

# Function to extract all dates from a given text
def _extract_source_dates(text: str, default_year: Optional[int] = None) -> List[date]:
    found = set()
    for match in re.finditer(r"\b\d{4}-\d{2}-\d{2}(?=\b|T)", text):
        try:
            found.add(date.fromisoformat(match.group()))
        except ValueError:
            continue
    month_names = "|".join(
        re.escape(name)
        for month in range(1, 13)
        for name in (calendar.month_name[month], calendar.month_abbr[month])
    )
    date_pattern = re.compile(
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
    for match in date_pattern.finditer(text):
        month_name = match.group("month") or match.group("month_first")
        day_number = int(match.group("day") or match.group("day_first"))
        year_value = match.group("year") or match.group("year_first")
        year_number = int(year_value) if year_value else default_year
        if year_number is None:
            continue
        try:
            found.add(
                date(year_number, month_numbers[month_name.lower()], day_number)
            )
        except ValueError:
            continue
    return sorted(found)

# Function to format a draft report into a Markdown string, including customer summary, internal detail, source references, and warnings.
def _supported_fact_dates(
    facts: Dict[str, Any], include_internal_review_only: bool = True
) -> List[str]:
    scan_facts = facts
    if not include_internal_review_only:
        scan_facts = {
            key: value
            for key, value in facts.items()
            if key != "time_unverified_meeting_notes_internal_review_only"
        }
    supported = set(_extract_source_dates(json.dumps(scan_facts, ensure_ascii=False)))
    sections = ["meeting_notes_during_period", "historical_meeting_notes"]
    if include_internal_review_only:
        sections.append("time_unverified_meeting_notes_internal_review_only")
    for section in sections:
        for note in facts.get(section, []):
            note_date = date.fromisoformat(note["date"])
            supported.update(
                _extract_source_dates(note["content"], default_year=note_date.year)
            )
    return sorted(item.isoformat() for item in supported)

#Function that checks for discrepancy with go-live dates between Jira and HubSpot, and extracts relevant statements from meeting notes, returning a context dictionary and any warnings.
#Generates warnings for consultant review
def _go_live_context(
    bundle: ProjectBundle, cutoff_date: date
) -> Tuple[Dict[str, Any], List[str]]:
    jira_milestones = [
        {
            "source_id": issue["key"],
            "summary": issue.get("summary", ""),
            "date": issue.get("duedate"),
        }
        for issue in bundle.jira_export["issues"]
        if isinstance(issue, dict)
        and issue.get("issuetype") == "Milestone"
        and "go-live" in issue.get("summary", "").lower()
        and "readiness" not in issue.get("summary", "").lower()
        and issue.get("duedate")
    ]
    hubspot_date = bundle.deal.get("contracted_go_live")
    baseline_dates = {
        item["date"] for item in jira_milestones if item["date"]
    }
    if hubspot_date:
        baseline_dates.add(hubspot_date)

    warnings: List[str] = []
    if len(baseline_dates) > 1:
        warnings.append(
            "Jira actual go-live milestone and HubSpot contracted go-live dates "
            "conflict; confirm the correct date."
        )

    note_statements = []
    updates_by_source: Dict[str, Dict[str, Set[str]]] = {}
    for note in bundle.meeting_notes:
        if note.meeting_date >= cutoff_date:
            continue
        for line in note.content.splitlines():
            if "go-live" not in line.lower():
                continue
            dates = _extract_source_dates(line, note.meeting_date.year)
            if not dates:
                continue
            conditional_match = re.search(
                r"\b(?:conditional(?:ly)? on|provided(?: that)?|if|unless|subject to)\b",
                line,
                re.I,
            )
            go_live_match = re.search(r"\bgo[- ]live\b", line, re.I)
            go_live_text = line[go_live_match.start():] if go_live_match else line
            if (
                conditional_match
                and go_live_match
                and conditional_match.start() > go_live_match.start()
            ):
                go_live_text = line[
                    go_live_match.start():conditional_match.start()
                ]
            go_live_dates = _extract_source_dates(go_live_text, note.meeting_date.year)
            go_live_date_set = set(go_live_dates)
            condition_dates = [
                item for item in dates if item not in go_live_date_set
            ] if conditional_match else []
            conditional = bool(
                conditional_match
            )
            statement = {
                "source_id": note.source_id,
                "date": note.meeting_date.isoformat(),
                "statement": line.strip(),
                "dates": [item.isoformat() for item in dates],
                "go_live_dates": [item.isoformat() for item in go_live_dates],
                "condition_dates": [item.isoformat() for item in condition_dates],
                "conditional": conditional,
            }
            note_statements.append(statement)
            changed_dates = [
                item.isoformat()
                for item in go_live_dates
                if item.isoformat() not in baseline_dates
            ]
            if changed_dates:
                update = updates_by_source.setdefault(
                    note.source_id,
                    {"changed_dates": set(), "condition_dates": set()},
                )
                update["changed_dates"].update(changed_dates)
                update["condition_dates"].update(
                    item.isoformat() for item in condition_dates
                )

    for source_id, update in updates_by_source.items():
        qualifier = "conditional " if update["condition_dates"] else ""
        confirmation = (
            "Confirm the revised date and verify condition date(s): {}.".format(
                ", ".join(sorted(update["condition_dates"]))
            )
            if update["condition_dates"]
            else "Confirm the revised date."
        )
        warnings.append(
            "Meeting note {} records a {}revised go-live date of {}; Jira/HubSpot "
            "show {}. {}"
            .format(
                source_id,
                qualifier,
                ", ".join(sorted(update["changed_dates"])),
                ", ".join(sorted(baseline_dates)) or "no date",
                confirmation,
            )
        )

    return (
        {
            "jira_actual_milestones": jira_milestones,
            "hubspot_contracted_date": hubspot_date,
            "meeting_note_statements": note_statements,
        },
        warnings,
    )

# Helper function for source_disagreements to normalize keywords in text, ignoring common words and handling plural forms.
def _normalized_keywords(text: str) -> Set[str]:
    ignored = {"a", "an", "and", "from", "in", "of", "on", "the", "to", "with"}
    words = re.findall(r"[a-z0-9]+", text.lower())
    return {
        word[:-1] if word.endswith("s") and len(word) > 4 else word
        for word in words
        if word not in ignored and len(word) > 2
    }

# Function to perform rule-based comparison of Jira issues and meeting notes to identify discrepancies, returning a list of disagreements with relevant details.
def _source_disagreements(
    current_items: List[Dict[str, Any]], notes: List[Any]
) -> List[Dict[str, str]]:
    disagreements: Dict[str, Dict[str, str]] = {}
    for item in current_items:
        issue_keywords = _normalized_keywords(item["summary"])
        if not issue_keywords:
            continue
        for note in notes:
            for sentence in re.split(r"(?<=[.!?])\s+", note.content):
                sentence_keywords = _normalized_keywords(sentence)
                mentions_issue = len(issue_keywords & sentence_keywords) >= 2
                says_complete = bool(
                    re.search(r"\b(done|complete|completed|fixed|resolved)\b", sentence, re.I)
                )
                says_unverified = bool(
                    re.search(
                        r"\b(not yet verified|not verified|awaiting verification|"
                        r"unverified)\b",
                        sentence,
                        re.I,
                    )
                )
                if mentions_issue and says_complete and says_unverified:
                    disagreements.setdefault(
                        item["source_id"],
                        {
                            "jira_source_id": item["source_id"],
                            "jira_summary": item["summary"],
                            "jira_status_at_export": item["status_at_export"],
                            "jira_due_date": item["due_date"] or "",
                            "meeting_source_id": note.source_id,
                            "meeting_date": note.meeting_date.isoformat(),
                            "meeting_statement": sentence.strip(),
                        },
                    )
    return list(disagreements.values())

# Function finds activities planned for next week in the meeting notes and organises them for the fact pack.
def _next_week_note_items(notes: List[Any], start: date, end: date) -> List[Dict[str, str]]:
    items = []
    for note in notes:
        for line in note.content.splitlines():
            dates = [
                item
                for item in _extract_source_dates(line, note.meeting_date.year)
                if start <= item <= end
            ]
            if not dates:
                continue
            text = line.strip().lstrip("-* ").strip()
            if not text:
                continue
            if re.search(
                r"\b(if|unless|conditional|provided|subject to)\b|"
                r"\bafter\s+(?:the|a|an)\b",
                text,
                re.I,
            ):
                activity_type = "conditional_action"
            elif re.search(r"\b(workshop|test run|meeting|scheduled|set for|planned)\b", text, re.I):
                activity_type = "scheduled_event"
            elif re.search(r"\b(due|by|deadline|confirm|expected)\b", text, re.I):
                activity_type = "deadline"
            else:
                activity_type = "dated_action"
            items.append(
                {
                    "source_id": note.source_id,
                    "note_date": note.meeting_date.isoformat(),
                    "date": ", ".join(item.isoformat() for item in dates),
                    "activity_type": activity_type,
                    "statement": text,
                }
            )
    return items

# Cleans up and consolidates warnings, removing duplicates and merging related warnings for the same Jira issue.
def _consolidate_warnings(warnings: List[str]) -> List[str]:
    consolidated = []
    seen = set()
    issue_indexes: Dict[str, int] = {}
    for warning in warnings:
        normalized = " ".join(re.sub(r"[^a-z0-9]+", " ", warning.lower()).split())
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        issue_ids = re.findall(r"\b[A-Z][A-Z0-9]+-\d+\b", warning)
        if issue_ids:
            issue_id = issue_ids[0]
            if issue_id in issue_indexes:
                index = issue_indexes[issue_id]
                consolidated[index] = "{} {}".format(
                    consolidated[index], warning
                )
                continue
            issue_indexes[issue_id] = len(consolidated)
        consolidated.append(warning)
    return consolidated

# Extracts Jira activities within a specified date range, returning a list of activity records and any warnings.
def _jira_activity(
    bundle: ProjectBundle, start: datetime, cutoff: datetime
) -> Tuple[List[Dict[str, str]], List[str]]:
    activity: List[Dict[str, str]] = []
    warnings: List[str] = []
    for issue in bundle.jira_export["issues"]:
        if not isinstance(issue, dict):
            continue
        issue_details = {
            "source_id": issue.get("key", ""),
            "issue_summary": issue.get("summary") or "",
            "issue_type": issue.get("issuetype") or "",
            "project_phase": issue.get("epic") or "",
        }

        created_value = issue.get("created")
        if created_value:
            try:
                created_at = datetime.fromisoformat(created_value)
            except (TypeError, ValueError):
                warnings.append(
                    "Jira issue {} has a malformed creation timestamp; creation "
                    "activity was excluded.".format(issue_details["source_id"])
                )
            else:
                if created_at.tzinfo is None or created_at.utcoffset() is None:
                    warnings.append(
                        "Jira issue {} has a creation timestamp without a timezone; "
                        "creation activity was excluded.".format(
                            issue_details["source_id"]
                        )
                    )
                elif start <= created_at <= cutoff:
                    activity.append(
                        dict(
                            issue_details,
                            activity_type="created",
                            date=created_at.isoformat(),
                            item="Issue created.",
                        )
                    )

        for change in issue.get("changelog", []):
            try:
                occurred_at = datetime.fromisoformat(change["at"])
            except (KeyError, TypeError, ValueError):
                warnings.append(
                    "Jira issue {} has a malformed changelog timestamp; that "
                    "change was excluded.".format(issue_details["source_id"])
                )
                continue
            if occurred_at.tzinfo is None or occurred_at.utcoffset() is None:
                warnings.append(
                    "Jira issue {} has a changelog timestamp without a timezone; "
                    "that change was excluded.".format(issue_details["source_id"])
                )
                continue
            if start <= occurred_at <= cutoff:
                activity.append(
                    dict(
                        issue_details,
                        activity_type="changelog",
                        date=occurred_at.isoformat(),
                        item="Jira recorded {} changing from {} to {}.".format(
                            change.get("field", "field"),
                            change.get("from", "unknown"),
                            change.get("to", "unknown"),
                        ),
                    )
                )
    return activity, warnings

# Function that builds the fact pack for the AI model by extracting relevant information from the project bundle and draft request, returning a dictionary of facts, valid source references, and any warnings.
def build_fact_pack(
    bundle: ProjectBundle, request: DraftRequest
) -> Tuple[Dict[str, Any], List[str], List[str]]:
    monday, friday = _reporting_period(request.reporting_week)
    next_monday, next_friday = _next_reporting_period(monday, friday)
    try:
        jira_cutoff = datetime.fromisoformat(
            bundle.jira_export["export"]["exported_at"]
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise DataLoadError("The Jira export timestamp is invalid.") from exc
    cutoff = min(jira_cutoff, bundle.hubspot_exported_at)

    start = datetime.combine(monday, time.min, tzinfo=cutoff.tzinfo)
    cutoff_date = cutoff.date()
    notes_in_period = [
        note
        for note in bundle.meeting_notes
        if monday <= note.meeting_date <= friday
        and note.meeting_date < cutoff_date
    ]
    historical_notes = [
        note
        for note in bundle.meeting_notes
        if note.meeting_date < monday and note.meeting_date < cutoff_date
    ]
    time_unverified_notes = [
        note
        for note in bundle.meeting_notes
        if note.meeting_date == cutoff_date and monday <= note.meeting_date <= friday
    ]

    activity, activity_warnings = _jira_activity(bundle, start, cutoff)
    warnings = list(bundle.warnings) + activity_warnings
    current_items = []
    jira_exported_at = datetime.fromisoformat(
        bundle.jira_export["export"]["exported_at"]
    )
    if jira_exported_at <= cutoff:
        for issue in bundle.jira_export["issues"]:
            if not isinstance(issue, dict):
                continue
            if issue.get("status", "").lower() not in ("done", "closed"):
                current_items.append(
                    {
                        "source_id": issue.get("key", ""),
                        "summary": issue.get("summary", ""),
                        "issue_type": issue.get("issuetype", ""),
                        "project_phase": issue.get("epic", ""),
                        "status_at_export": issue.get("status", ""),
                        "due_date": issue.get("duedate"),
                        "last_updated": issue.get("updated"),
                    }
                )
    else:
        warnings.append(
            "Jira's current-status snapshot is later than the information cutoff "
            "and was excluded."
        )

    warnings.append(
        "Exports stop at {}; events or deliveries after this cutoff are unconfirmed.".format(
            cutoff.isoformat()
        )
    )
    for note in time_unverified_notes:
        warnings.append(
            "Meeting note {} dated {} has no time; it is internal-review-only and "
            "is not confirmed pre-cutoff evidence."
            .format(note.source_id, note.meeting_date.isoformat())
        )

    go_live_context, go_live_warnings = _go_live_context(bundle, cutoff_date)
    warnings.extend(go_live_warnings)
    source_disagreements = _source_disagreements(current_items, notes_in_period)
    for disagreement in source_disagreements:
        warnings.append(
            "Sources disagree for Jira item {}: Jira shows {} with due date {}, "
            "while meeting note {} on {} says the fix is done but not yet verified. "
            "Consultant review is required; do not claim either completion or a "
            "missed deadline as settled fact."
            .format(
                disagreement["jira_source_id"],
                disagreement["jira_status_at_export"],
                disagreement["jira_due_date"] or "no due date",
                disagreement["meeting_source_id"],
                disagreement["meeting_date"],
            )
        )

    next_week_jira_items = []
    for item in current_items:
        due_date = item.get("due_date")
        if not due_date:
            continue
        try:
            parsed_due_date = date.fromisoformat(due_date)
        except ValueError:
            warnings.append(
                "Jira item {} has an invalid due date and was excluded from "
                "next-week activity.".format(item["source_id"])
            )
            continue
        if next_monday <= parsed_due_date <= next_friday:
            next_week_jira_items.append(
                dict(
                    item,
                    activity_type="deadline",
                    due_date_is_completion_guarantee=False,
                )
            )

    next_week_note_items = _next_week_note_items(
        notes_in_period + historical_notes, next_monday, next_friday
    )

    hubspot_source_id = str(bundle.deal.get("deal_id", ""))
    source_references = list(
        dict.fromkeys(
            [item["source_id"] for item in activity]
            + [item["source_id"] for item in current_items]
            + [note.source_id for note in notes_in_period]
            + [note.source_id for note in time_unverified_notes]
            + [note.source_id for note in historical_notes]
            + [hubspot_source_id]
        )
    )

    internal_names = set()
    included_notes = notes_in_period + time_unverified_notes + historical_notes
    for note in included_notes:
        internal_names.update(note.internal_staff_names)
        for name in note.internal_staff_names:
            internal_names.update(name.split())
    included_jira_ids = {
        item["source_id"] for item in activity + current_items
    }
    if jira_exported_at <= cutoff:
        for issue in bundle.jira_export["issues"]:
            if not isinstance(issue, dict) or issue.get("key") not in included_jira_ids:
                continue
            for name in (issue.get("assignee"), issue.get("reporter")):
                if isinstance(name, str) and name.strip():
                    internal_names.add(name.strip())
                    internal_names.update(name.split())

    facts = {
        "project": bundle.project,
        "customer": bundle.jira_export["export"]["project"].get("name"),
        "reporting_week": request.reporting_week,
        "reporting_period": "{} to {}".format(monday.isoformat(), friday.isoformat()),
        "current_reporting_period": {
            "start": monday.isoformat(),
            "end": friday.isoformat(),
        },
        "next_reporting_period": {
            "start": next_monday.isoformat(),
            "end": next_friday.isoformat(),
        },
        "information_cutoff": cutoff.isoformat(),
        "jira_activity_during_period": activity,
        "current_open_jira_items_at_export": current_items,
        "next_week_jira_items": next_week_jira_items,
        "next_week_meeting_note_items": next_week_note_items,
        "meeting_notes_during_period": [
            {
                "source_id": note.source_id,
                "date": note.meeting_date.isoformat(),
                "title": note.title,
                "content": note.content,
            }
            for note in notes_in_period
        ],
        "time_unverified_meeting_notes_internal_review_only": [
            {
                "source_id": note.source_id,
                "date": note.meeting_date.isoformat(),
                "title": note.title,
                "content": note.content,
                "cutoff_order_confirmed": False,
                "evidence_status": "time_unverified_internal_review_only",
            }
            for note in time_unverified_notes
        ],
        "source_disagreements": source_disagreements,
        "historical_meeting_notes": [
            {
                "source_id": note.source_id,
                "date": note.meeting_date.isoformat(),
                "title": note.title,
                "content": note.content,
            }
            for note in historical_notes
        ],
        "hubspot_context": {
            "source_id": str(bundle.deal.get("deal_id", "")),
            "contracted_go_live": bundle.deal.get("contracted_go_live"),
            "modules": bundle.deal.get("modules", []),
        },
        "go_live_context": go_live_context,
        "allowed_source_references": source_references,
        "customer_summary_must_not_include_internal_staff_names": sorted(
            internal_names
        ),
        "deterministic_warnings": _consolidate_warnings(warnings),
        "style_guidance": (
            "Follow the reference's concise, neutral tone and five numbered, labeled "
            "customer-summary lines: Overall status, Done this week, Next week, Risk, "
            "and Key milestone, in that order. Keep internal detail separate and "
            "concise. The reference supplies formatting only; none of its facts are "
            "evidence for this report."
        ),
    }
    supported_dates = _supported_fact_dates(facts)
    customer_supported_dates = _supported_fact_dates(
        facts, include_internal_review_only=False
    )
    facts["supported_dates"] = supported_dates
    facts["customer_supported_dates"] = customer_supported_dates
    return facts, source_references, _consolidate_warnings(warnings)

# Class that generates draft reports by loading project data, building a fact pack, and using an LLM client to produce and validate the report content.
class ReportGenerator:
    def __init__(self, repository: DataRepository, llm_client: LLMClient):
        self.repository = repository
        self.llm_client = llm_client

    def generate(self, request: DraftRequest) -> DraftResponse:
        monday, friday = _reporting_period(request.reporting_week)
        bundle = self.repository.load_project(request.project)
        facts, valid_references, deterministic_warnings = build_fact_pack(
            bundle, request
        )
        generated: GeneratedContent = self.llm_client.generate_report(facts)
        for correction_attempt in range(3):
            try:
                generated = validate_generated_content(
                    generated,
                    valid_references,
                    prohibited_customer_names=facts[
                        "customer_summary_must_not_include_internal_staff_names"
                    ],
                    supported_dates=facts["supported_dates"],
                    customer_supported_dates=facts["customer_supported_dates"],
                )
                break
            except ModelOutputError as validation_error:
                if correction_attempt == 2:
                    raise
                retry_facts = dict(facts)
                retry_facts["validation_feedback"] = (
                    "The previous draft failed validation: {}. This is correction "
                    "attempt {} of 2. Generate a complete replacement that addresses "
                    "the validation issue. Use only dates and references explicitly "
                    "supported by this fact pack. Do not guess or silently alter an "
                    "unsupported date; omit it or state that it requires review. Keep "
                    "the customer summary free of internal-processing and technical "
                    "language."
                ).format(validation_error, correction_attempt + 1)
                generated = self.llm_client.generate_report(retry_facts)

        warnings = _consolidate_warnings(deterministic_warnings + generated.warnings)
        return DraftResponse(
            project=request.project,
            customer_name=bundle.jira_export["export"]["project"].get("name", ""),
            reporting_week=request.reporting_week,
            reporting_period="{} to {}".format(monday.isoformat(), friday.isoformat()),
            information_cutoff=facts["information_cutoff"],
            customer_summary=generated.customer_summary,
            internal_detail=generated.internal_detail,
            source_references=generated.source_references,
            warnings=warnings,
        )
