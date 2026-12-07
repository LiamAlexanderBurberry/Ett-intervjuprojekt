from pathlib import Path
from copy import deepcopy
import json
from datetime import datetime
from typing import Any, Dict

import pytest

from data_loader import DataLoadError, DataRepository, UnknownProjectError
from models import DraftRequest, GeneratedContent
from report_generator import (
    ReportGenerator,
    UnsupportedReportingWeek,
    _consolidate_warnings,
    _jira_activity,
    build_fact_pack,
)
from validator import ModelOutputError, validate_generated_content


ROOT = Path(__file__).resolve().parents[1]


class StubLLM:
    def __init__(self, content: GeneratedContent):
        self.content = content
        self.facts: Dict[str, Any] = {}

    def generate_report(self, facts: Dict[str, Any]) -> GeneratedContent:
        self.facts = facts
        return self.content


class SequenceLLM:
    def __init__(self, *contents: GeneratedContent):
        self.contents = list(contents)
        self.calls = []

    def generate_report(self, facts: Dict[str, Any]) -> GeneratedContent:
        self.calls.append(facts)
        return self.contents.pop(0)


def valid_content(*references: str) -> GeneratedContent:
    return GeneratedContent(
        customer_summary=[
            "1. Overall status: Review required.",
            "2. Done this week: No confirmed update.",
            "3. Next week: No confirmed update.",
            "4. Risk: No risk recorded.",
            "5. Key milestone: No confirmed update.",
        ],
        internal_detail=["Review the open dependencies before sharing."],
        source_references=list(references),
        warnings=[],
    )


def test_repository_links_jira_hubspot_and_meeting_notes():
    bundle = DataRepository(ROOT / "data-pack").load_project("nhk")

    assert bundle.project == "NHK"
    assert bundle.deal["jira_project"] == bundle.project
    assert any(note.project == bundle.project for note in bundle.meeting_notes)


def test_fact_pack_uses_cutoff_and_does_not_include_employee_sample_or_crm_private_data():
    bundle = DataRepository(ROOT / "data-pack").load_project("NHK")
    facts, references, warnings = build_fact_pack(
        bundle, DraftRequest(project="NHK", reporting_week=39)
    )
    serialized = str(facts)

    assert facts["reporting_period"] == "2026-09-21 to 2026-09-25"
    assert facts["information_cutoff"] == "2026-09-24T16:00:00+02:00"
    assert "NHK_status-report_week-38_2026-09-18.md" not in references
    assert "Overall status, Done this week, Next week, Risk, and Key milestone" in facts[
        "style_guidance"
    ]
    assert "2026-09-22_NHK_data-migration-workshop.md" in references
    assert "EmpNo;" not in serialized
    assert "48 750" not in serialized
    assert "tone.rasmussen@nordhavn.example" not in serialized
    assert any("after this cutoff are unconfirmed" in warning for warning in warnings)
    assert all(
        datetime_text.startswith("2026-09-21")
        or datetime_text.startswith("2026-09-22")
        or datetime_text.startswith("2026-09-23")
        or datetime_text.startswith("2026-09-24")
        for event in facts["jira_activity_during_period"]
        for datetime_text in [event["date"]]
    )


def test_iso_timestamp_date_is_supported_in_fact_pack():
    bundle = DataRepository(ROOT / "data-pack").load_project("NHK")
    facts, references, _ = build_fact_pack(
        bundle, DraftRequest(project="NHK", reporting_week=39)
    )
    content = valid_content(*references)
    content.internal_detail = ["Jira item NHK-120 was last updated 2026-07-06."]

    assert "2026-07-06" in facts["supported_dates"]
    validate_generated_content(
        content,
        references,
        supported_dates=facts["supported_dates"],
        customer_supported_dates=facts["customer_supported_dates"],
    )


def test_unsupported_date_is_still_rejected():
    content = valid_content("jira-123")
    content.internal_detail = ["Jira item was updated 2026-07-07."]

    with pytest.raises(ModelOutputError, match="2026-07-07"):
        validate_generated_content(
            content,
            {"jira-123"},
            supported_dates={"2026-07-06"},
        )


def test_nhk_readiness_check_is_not_treated_as_go_live_milestone():
    bundle = DataRepository(ROOT / "data-pack").load_project("NHK")
    facts, _, warnings = build_fact_pack(
        bundle, DraftRequest(project="NHK", reporting_week=39)
    )

    assert [
        milestone["source_id"]
        for milestone in facts["go_live_context"]["jira_actual_milestones"]
    ] == ["NHK-127"]
    assert facts["go_live_context"]["jira_actual_milestones"][0]["date"] == (
        "2026-11-02"
    )
    assert facts["go_live_context"]["hubspot_contracted_date"] == "2026-11-02"
    assert not any("Jira actual go-live milestone and HubSpot" in item for item in warnings)
    assert not any("go-live date update" in item for item in warnings)


def test_nhk_jira_and_meeting_note_disagreement_is_surfaced():
    bundle = DataRepository(ROOT / "data-pack").load_project("NHK")
    facts, references, warnings = build_fact_pack(
        bundle, DraftRequest(project="NHK", reporting_week=39)
    )

    conflict = next(
        item
        for item in facts["source_disagreements"]
        if item["jira_source_id"] == "NHK-109"
    )
    assert conflict["jira_status_at_export"] == "In Progress"
    assert conflict["jira_due_date"] == "2026-09-18"
    assert conflict["meeting_source_id"] == "2026-09-22_NHK_data-migration-workshop.md"
    assert "done but not yet verified" in conflict["meeting_statement"]
    assert "NHK-109" in references
    assert any(
        "do not claim either completion or a missed deadline" in warning
        for warning in warnings
    )


def test_vle_conditional_meeting_go_live_update_is_surfaced():
    bundle = DataRepository(ROOT / "data-pack").load_project("VLE")
    facts, _, warnings = build_fact_pack(
        bundle, DraftRequest(project="VLE", reporting_week=39)
    )

    statements = facts["go_live_context"]["meeting_note_statements"]
    update = next(
        statement
        for statement in statements
        if "9 November 2026" in statement["statement"]
    )
    assert update["conditional"] is True
    assert update["dates"] == ["2026-09-25", "2026-10-19", "2026-11-09"]
    assert update["go_live_dates"] == ["2026-10-19", "2026-11-09"]
    assert update["condition_dates"] == ["2026-09-25"]
    go_live_warnings = [item for item in warnings if "go-live" in item.lower()]
    assert len(go_live_warnings) == 1
    assert "2026-11-09" in go_live_warnings[0]
    assert "2026-10-19" in go_live_warnings[0]
    assert "2026-09-25" in go_live_warnings[0]
    assert "records a conditional revised go-live date" in go_live_warnings[0]


def test_go_live_condition_date_is_separated_when_condition_precedes_date():
    bundle = deepcopy(DataRepository(ROOT / "data-pack").load_project("VLE"))
    steering_note = next(
        note
        for note in bundle.meeting_notes
        if note.source_id == "2026-09-23_VLE_steering-group.md"
    )
    steering_note.content = (
        "If the payroll master file arrives by 25 September, go-live moves "
        "from 19 October to 9 November 2026."
    )

    facts, _, warnings = build_fact_pack(
        bundle, DraftRequest(project="VLE", reporting_week=39)
    )

    statement = facts["go_live_context"]["meeting_note_statements"][0]
    assert statement["go_live_dates"] == ["2026-10-19", "2026-11-09"]
    assert statement["condition_dates"] == ["2026-09-25"]
    go_live_warning = next(item for item in warnings if "revised go-live" in item)
    assert "2026-09-25" in go_live_warning
    assert "2026-11-09" in go_live_warning


def test_fact_pack_includes_current_and_next_reporting_periods():
    bundle = DataRepository(ROOT / "data-pack").load_project("VLE")
    facts, _, _ = build_fact_pack(
        bundle, DraftRequest(project="VLE", reporting_week=39)
    )

    assert facts["current_reporting_period"] == {
        "start": "2026-09-21",
        "end": "2026-09-25",
    }
    assert facts["next_reporting_period"] == {
        "start": "2026-09-28",
        "end": "2026-10-02",
    }


def test_nhk_next_week_deadline_and_test_run_are_explicitly_fact_packed():
    bundle = DataRepository(ROOT / "data-pack").load_project("NHK")
    facts, references, _ = build_fact_pack(
        bundle, DraftRequest(project="NHK", reporting_week=39)
    )

    jira_test_run = next(
        item
        for item in facts["next_week_jira_items"]
        if item["source_id"] == "NHK-108"
    )
    assert jira_test_run["due_date"] == "2026-10-02"
    assert jira_test_run["activity_type"] == "deadline"
    assert jira_test_run["due_date_is_completion_guarantee"] is False
    legacy_confirmation = next(
        item
        for item in facts["next_week_meeting_note_items"]
        if "legacy codes" in item["statement"].lower()
    )
    assert legacy_confirmation["date"] == "2026-09-29"
    assert legacy_confirmation["activity_type"] == "deadline"
    assert legacy_confirmation["source_id"] in references
    test_run_note = next(
        item
        for item in facts["next_week_meeting_note_items"]
        if "test run 2" in item["statement"].lower()
        and "after the duplicate fix" in item["statement"].lower()
    )
    assert test_run_note["date"] == "2026-10-02"
    assert test_run_note["activity_type"] == "conditional_action"


def test_kvl_next_week_workshop_is_surfaced_as_a_scheduled_event():
    bundle = DataRepository(ROOT / "data-pack").load_project("KVL")
    facts, references, _ = build_fact_pack(
        bundle, DraftRequest(project="KVL", reporting_week=39)
    )

    workshop = next(
        item
        for item in facts["next_week_meeting_note_items"]
        if "absence requirements workshop" in item["statement"].lower()
    )
    assert workshop["date"] == "2026-10-01"
    assert workshop["activity_type"] == "scheduled_event"
    assert workshop["source_id"] in references


def test_vle_steering_group_decision_is_in_weekly_progress_evidence():
    bundle = DataRepository(ROOT / "data-pack").load_project("VLE")
    facts, _, _ = build_fact_pack(
        bundle, DraftRequest(project="VLE", reporting_week=39)
    )

    steering_note = next(
        note
        for note in facts["meeting_notes_during_period"]
        if note["source_id"] == "2026-09-23_VLE_steering-group.md"
    )
    assert "Go-live moves from 19 October to 9 November 2026" in steering_note["content"]
    assert "No Jira task was closed" not in str(facts["meeting_notes_during_period"])


def test_jira_closure_activity_is_described_as_a_status_change():
    bundle = DataRepository(ROOT / "data-pack").load_project("KVL")
    start = datetime.fromisoformat("2026-09-21T00:00:00+02:00")

    activity, _ = _jira_activity(bundle, start, bundle.hubspot_exported_at)
    completion = next(item for item in activity if item["source_id"] == "KVL-301")

    assert completion["item"] == "Jira recorded status changing from Open to Closed."


def test_kvl_same_day_meeting_time_is_flagged_as_uncertain():
    bundle = DataRepository(ROOT / "data-pack").load_project("KVL")
    facts, references, warnings = build_fact_pack(
        bundle, DraftRequest(project="KVL", reporting_week=39)
    )

    assert any(
        "internal-review-only" in warning
        for warning in warnings
    )
    note = facts["time_unverified_meeting_notes_internal_review_only"][0]
    assert note["source_id"] == "2026-09-24_KVL_weekly-check-in.md"
    assert note["cutoff_order_confirmed"] is False
    assert "New estimate 30 September." in note["content"]
    assert note["source_id"] in references
    assert "2026-09-30" in facts["supported_dates"]
    assert "2026-09-30" not in facts["customer_supported_dates"]
    assert note["evidence_status"] == "time_unverified_internal_review_only"
    assert any(note["source_id"] in warning for warning in warnings)


def test_time_unverified_note_date_cannot_support_customer_summary():
    bundle = DataRepository(ROOT / "data-pack").load_project("KVL")
    facts, references, _ = build_fact_pack(
        bundle, DraftRequest(project="KVL", reporting_week=39)
    )
    content = valid_content(*references)
    content.customer_summary[2] = (
        "3. Next week: Org structure delivery is estimated for 2026-09-30."
    )

    with pytest.raises(ModelOutputError, match="2026-09-30"):
        validate_generated_content(
            content,
            references,
            supported_dates=facts["supported_dates"],
            customer_supported_dates=facts["customer_supported_dates"],
        )


def test_jira_activity_describes_completed_issue_with_context():
    bundle = DataRepository(ROOT / "data-pack").load_project("KVL")
    cutoff = bundle.hubspot_exported_at
    start = datetime.fromisoformat("2026-09-21T00:00:00+02:00")

    activity, warnings = _jira_activity(bundle, start, cutoff)
    completion = next(item for item in activity if item["source_id"] == "KVL-301")

    assert completion["issue_summary"] == "Kick-off workshop with Kvarnby Logistik"
    assert completion["issue_type"] == "Task"
    assert completion["project_phase"] == "Project setup"
    assert completion["item"] == "Jira recorded status changing from Open to Closed."
    assert not warnings


def test_jira_activity_includes_new_issue_created_during_reporting_period():
    bundle = deepcopy(DataRepository(ROOT / "data-pack").load_project("NHK"))
    bundle.jira_export["issues"].append(
        {
            "key": "NHK-NEW",
            "summary": "New in-period task",
            "issuetype": "Task",
            "epic": "Data migration",
            "created": "2026-09-23T12:00:00+02:00",
            "changelog": [],
        }
    )
    start = datetime.fromisoformat("2026-09-21T00:00:00+02:00")

    activity, warnings = _jira_activity(bundle, start, bundle.hubspot_exported_at)
    created = next(item for item in activity if item["source_id"] == "NHK-NEW")

    assert created["activity_type"] == "created"
    assert created["issue_summary"] == "New in-period task"
    assert created["project_phase"] == "Data migration"
    assert not warnings


def test_naive_and_malformed_changelog_timestamps_are_flagged_and_excluded():
    bundle = deepcopy(DataRepository(ROOT / "data-pack").load_project("KVL"))
    first_issue = next(
        issue for issue in bundle.jira_export["issues"] if issue["changelog"]
    )
    first_issue["changelog"][0]["at"] = "2026-09-22T13:00:00"
    second_issue = next(
        issue
        for issue in bundle.jira_export["issues"]
        if issue["changelog"] and issue["key"] != first_issue["key"]
    )
    second_issue["changelog"][0]["at"] = "not-a-timestamp"
    start = datetime.fromisoformat("2026-09-21T00:00:00+02:00")

    activity, warnings = _jira_activity(bundle, start, bundle.hubspot_exported_at)

    assert all(item["source_id"] != first_issue["key"] for item in activity)
    assert all(item["source_id"] != second_issue["key"] for item in activity)
    assert any("without a timezone" in warning for warning in warnings)
    assert any("malformed changelog timestamp" in warning for warning in warnings)


def test_report_generation_returns_five_lines_and_valid_references():
    repository = DataRepository(ROOT / "data-pack")
    bundle = repository.load_project("VLE")
    issue_reference = "VLE-205"
    model = StubLLM(valid_content(issue_reference))

    result = ReportGenerator(repository, model).generate(
        DraftRequest(project="VLE", reporting_week=39)
    )

    assert result.status == "ready_for_review"
    assert len(result.customer_summary) == 5
    assert result.reporting_period == "2026-09-21 to 2026-09-25"
    assert result.information_cutoff == "2026-09-24T16:00:00+02:00"
    assert any("Exports stop at" in warning for warning in result.warnings)
    assert model.facts["current_open_jira_items_at_export"]
    included_source_ids = {
        event["source_id"] for event in model.facts["jira_activity_during_period"]
    }
    included_source_ids.update(
        item["source_id"]
        for item in model.facts["current_open_jira_items_at_export"]
    )
    included_source_ids.update(
        note["source_id"]
        for key in ("meeting_notes_during_period", "historical_meeting_notes")
        for note in model.facts[key]
    )
    included_source_ids.add(model.facts["hubspot_context"]["source_id"])
    assert set(model.facts["allowed_source_references"]) == included_source_ids
    assert "VLE-201" not in model.facts["allowed_source_references"]


def test_unknown_project_is_rejected():
    with pytest.raises(UnknownProjectError):
        DataRepository(ROOT / "data-pack").load_project("ABC")


def test_malformed_required_json_is_reported(tmp_path: Path):
    jira_dir = tmp_path / "jira"
    hubspot_dir = tmp_path / "hubspot"
    jira_dir.mkdir()
    hubspot_dir.mkdir()
    (jira_dir / "NHK-nordhavn-kommune.json").write_text("{broken", encoding="utf-8")
    (hubspot_dir / "deals.json").write_text(
        json.dumps({"exported_at": "2026-09-24T16:00:00+02:00", "deals": []}),
        encoding="utf-8",
    )

    with pytest.raises(DataLoadError, match="malformed JSON"):
        DataRepository(tmp_path).load_project("NHK")


def test_only_supplied_reporting_week_is_supported():
    with pytest.raises(UnsupportedReportingWeek):
        ReportGenerator(
            DataRepository(ROOT / "data-pack"), StubLLM(valid_content("NHK-101"))
        ).generate(DraftRequest(project="NHK", reporting_week=40))


def test_unknown_source_reference_is_rejected():
    content = valid_content("NOT-A-REAL-RECORD")

    with pytest.raises(ModelOutputError, match="not present in the loaded data"):
        validate_generated_content(content, {"NHK-101"})


def test_internal_process_language_is_rejected_from_customer_summary():
    content = valid_content("NHK-101")
    content.customer_summary[1] = (
        "2. Done this week: Jira recorded the technical status change."
    )

    with pytest.raises(ModelOutputError, match="internal processing or technical"):
        validate_generated_content(content, {"NHK-101"})


def test_source_data_wording_is_not_mistaken_for_internal_process_language():
    content = valid_content("NHK-101")
    content.customer_summary[2] = (
        "3. Next week: The available source data does not confirm any scheduled activity."
    )

    validate_generated_content(content, {"NHK-101"})


def test_near_duplicate_warnings_are_consolidated_without_losing_other_issues():
    first = (
        "Sources disagree for Jira item NHK-109: status differs and needs review."
    )
    near_duplicate = (
        "Sources disagree for Jira item NHK-109: status differs and needs review!"
    )
    distinct = "Jira item NHK-110 has a separate outstanding dependency."

    same_issue_detail = "Jira item NHK-109 also has an unresolved verification step."
    consolidated = _consolidate_warnings(
        [first, near_duplicate, same_issue_detail, distinct]
    )
    assert len(consolidated) == 2
    assert consolidated[0] == first + " " + same_issue_detail
    assert consolidated[1] == distinct


def test_customer_summary_must_follow_reference_labels_and_order():
    with pytest.raises(ValueError, match="five numbered reference labels"):
        GeneratedContent(
            customer_summary=[
                "Overall status: Amber.",
                "2. Done this week: Complete.",
                "3. Next week: Continue.",
                "4. Risk: None.",
                "5. Key milestone: Go-live.",
            ],
            internal_detail=["Review outstanding items."],
            source_references=["NHK-101"],
            warnings=[],
        )


def test_internal_staff_names_are_rejected_from_customer_summary():
    content = valid_content("NHK-101")
    content.customer_summary[1] = (
        "2. Done this week: Maja Lindqvist completed the configuration."
    )

    with pytest.raises(ModelOutputError, match="internal staff name"):
        validate_generated_content(content, {"NHK-101"}, ["Maja Lindqvist", "Maja"])


def test_internal_meeting_attendees_are_added_to_customer_summary_exclusions():
    bundle = DataRepository(ROOT / "data-pack").load_project("VLE")
    facts, _, _ = build_fact_pack(
        bundle, DraftRequest(project="VLE", reporting_week=39)
    )

    assert "Jonas" in facts["customer_summary_must_not_include_internal_staff_names"]
    assert "Sara" in facts["customer_summary_must_not_include_internal_staff_names"]
    assert "Henrik" in facts["customer_summary_must_not_include_internal_staff_names"]


def test_kvl_deadline_with_incorrect_year_is_rejected():
    repository = DataRepository(ROOT / "data-pack")
    content = valid_content("KVL-305")
    content.customer_summary[3] = (
        "4. Risk: Org structure file is due 2025-09-25."
    )
    generator = ReportGenerator(repository, StubLLM(content))

    with pytest.raises(ModelOutputError, match="2025-09-25"):
        generator.generate(DraftRequest(project="KVL", reporting_week=39))


def test_unsupported_generated_date_gets_one_corrective_generation_attempt():
    repository = DataRepository(ROOT / "data-pack")
    invalid = valid_content("KVL-305")
    invalid.internal_detail = ["A delivery estimate is 2030-09-30."]
    corrected = valid_content("KVL-305")
    model = SequenceLLM(invalid, corrected)

    result = ReportGenerator(repository, model).generate(
        DraftRequest(project="KVL", reporting_week=39)
    )

    assert result.status == "ready_for_review"
    assert len(model.calls) == 2
    assert "validation_feedback" not in model.calls[0]
    assert "2030-09-30" in model.calls[1]["validation_feedback"]
    assert "attempt 1 of 2" in model.calls[1]["validation_feedback"]


def test_second_correction_can_resolve_a_different_validation_error():
    repository = DataRepository(ROOT / "data-pack")
    invalid_date = valid_content("KVL-305")
    invalid_date.internal_detail = ["A delivery estimate is 2030-09-30."]
    internal_language = valid_content("KVL-305")
    internal_language.customer_summary[1] = (
        "2. Done this week: Jira recorded the technical status change."
    )
    corrected = valid_content("KVL-305")
    model = SequenceLLM(invalid_date, internal_language, corrected)

    result = ReportGenerator(repository, model).generate(
        DraftRequest(project="KVL", reporting_week=39)
    )

    assert result.status == "ready_for_review"
    assert len(model.calls) == 3
    assert "2030-09-30" in model.calls[1]["validation_feedback"]
    assert "internal processing or technical language" in (
        model.calls[2]["validation_feedback"]
    )
    assert "attempt 2 of 2" in model.calls[2]["validation_feedback"]


def test_generation_still_fails_after_two_invalid_corrections():
    repository = DataRepository(ROOT / "data-pack")
    invalid_date = valid_content("KVL-305")
    invalid_date.internal_detail = ["A delivery estimate is 2030-09-30."]
    still_invalid = valid_content("KVL-305")
    still_invalid.customer_summary[1] = (
        "2. Done this week: Jira recorded the technical status change."
    )
    still_invalid_again = valid_content("KVL-305")
    still_invalid_again.customer_summary[1] = (
        "2. Done this week: The update is under internal review."
    )
    model = SequenceLLM(invalid_date, still_invalid, still_invalid_again)

    with pytest.raises(ModelOutputError, match="internal processing or technical"):
        ReportGenerator(repository, model).generate(
            DraftRequest(project="KVL", reporting_week=39)
        )

    assert len(model.calls) == 3


def test_generated_date_without_year_is_flagged_for_review():
    content = valid_content("KVL-305")
    content.internal_detail = ["Org structure file is due 25 September."]

    with pytest.raises(ModelOutputError, match="lack a verifiable year"):
        validate_generated_content(
            content,
            {"KVL-305"},
            supported_dates={"2026-09-25"},
        )
