import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List


PROJECT_JIRA_FILES = {
    "NHK": "NHK-nordhavn-kommune.json",
    "VLE": "VLE-vestlandske-energi.json",
    "KVL": "KVL-kvarnby-logistik.json",
}

# Custom exception classes for handling data loading errors and unknown project errors.
class DataLoadError(Exception):
    pass

# Custom exception class for handling unknown project errors.
class UnknownProjectError(Exception):
    pass

# Custom exception class for handling unsupported reporting week errors.
@dataclass
class MeetingNote:
    source_id: str
    project: str
    meeting_date: date
    title: str
    content: str
    internal_staff_names: List[str]

# Custom exception class for handling unsupported reporting week errors.
@dataclass
class ProjectBundle:
    project: str
    jira_export: Dict[str, Any]
    deal: Dict[str, Any]
    hubspot_exported_at: datetime
    meeting_notes: List[MeetingNote]
    warnings: List[str]

# Function to read and parse a JSON file, raising a DataLoadError if the file is missing, malformed, or not valid UTF-8 JSON.
def _read_json(path: Path) -> Dict[str, Any]:
    try:
        with path.open(encoding="utf-8") as source_file:
            data = json.load(source_file)
    except FileNotFoundError as exc:
        raise DataLoadError("A required source file is missing: {}".format(path.name)) from exc
    except json.JSONDecodeError as exc:
        raise DataLoadError(
            "A source file contains malformed JSON: {}".format(path.name)
        ) from exc
    except UnicodeError as exc:
        raise DataLoadError(
            "A source file is not valid UTF-8 JSON: {}".format(path.name)
        ) from exc
    except OSError as exc:
        raise DataLoadError("A source file could not be read: {}".format(path.name)) from exc

    if not isinstance(data, dict):
        raise DataLoadError("A JSON source must contain an object: {}".format(path.name))
    return data

# Function to parse a meeting note from a Markdown file, extracting metadata and content, and returning a MeetingNote object.
def _parse_note(path: Path) -> MeetingNote:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise DataLoadError("A meeting note could not be read: {}".format(path.name)) from exc

    parts = text.split("---", 2)
    if len(parts) != 3 or parts[0].strip():
        raise ValueError("Missing YAML-style metadata")

    metadata: Dict[str, str] = {}
    for line in parts[1].splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        metadata[key.strip()] = value.strip()

    project = metadata.get("project")
    meeting_date = metadata.get("date")
    if not project or not meeting_date:
        raise ValueError("Meeting note needs project and date metadata")

    content = parts[2].strip()
    title_match = re.search(r"(?m)^#\s+(.+)$", content)
    title = title_match.group(1).strip() if title_match else path.stem
    content = re.sub(
        r"```.*?```", "[sample data omitted]", content, flags=re.DOTALL
    )
    internal_staff_names = re.findall(
        r"([^,]+?)\s*\(CatalystOne[^)]*\)", metadata.get("attendees", "")
    )
    return MeetingNote(
        source_id=path.name,
        project=project.upper(),
        meeting_date=date.fromisoformat(meeting_date),
        title=title,
        content=content,
        internal_staff_names=[name.strip() for name in internal_staff_names],
    )

# Class to manage the loading of project data from specified directories, including Jira exports, HubSpot deals, and meeting notes.
class DataRepository:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir

# Function to load project data, including Jira exports, HubSpot deals, and meeting notes, validating the structure and content of the data.
    def load_project(self, project: str) -> ProjectBundle:
        project = project.upper()
        jira_filename = PROJECT_JIRA_FILES.get(project)
        if jira_filename is None:
            raise UnknownProjectError("The requested project is not supported.")

        jira_export = _read_json(self.data_dir / "jira" / jira_filename)
        jira_metadata = jira_export.get("export")
        if not isinstance(jira_metadata, dict):
            raise DataLoadError("The Jira export has an invalid project structure.")
        export_project = jira_metadata.get("project")
        issues = jira_export.get("issues")
        if (
            not isinstance(export_project, dict)
            or export_project.get("key") != project
            or not isinstance(issues, list)
            or not issues
        ):
            raise DataLoadError("The Jira export has an invalid project structure.")
        if not isinstance(jira_metadata.get("exported_at"), str):
            raise DataLoadError("The Jira export is missing its export timestamp.")
        for issue in issues:
            if (
                not isinstance(issue, dict)
                or not isinstance(issue.get("key"), str)
                or not isinstance(issue.get("summary"), str)
                or not isinstance(issue.get("status"), str)
                or not isinstance(issue.get("changelog", []), list)
            ):
                raise DataLoadError("The Jira export contains an invalid issue record.")
            if any(
                not isinstance(change, dict) or not isinstance(change.get("at"), str)
                for change in issue.get("changelog", [])
            ):
                raise DataLoadError("The Jira export contains an invalid changelog record.")
            for change in issue.get("changelog", []):
                try:
                    datetime.fromisoformat(change["at"])
                except ValueError as exc:
                    raise DataLoadError(
                        "The Jira export contains an invalid changelog timestamp."
                    ) from exc

        hubspot = _read_json(self.data_dir / "hubspot" / "deals.json")
        deals = hubspot.get("deals")
        if not isinstance(deals, list):
            raise DataLoadError("The HubSpot export has an invalid deals structure.")
        hubspot_metadata = hubspot.get("export", {})
        if not isinstance(hubspot_metadata, dict) or not isinstance(
            hubspot_metadata.get("exported_at"), str
        ):
            raise DataLoadError("The HubSpot export is missing its export timestamp.")
        try:
            hubspot_exported_at = datetime.fromisoformat(
                hubspot_metadata["exported_at"]
            )
        except ValueError as exc:
            raise DataLoadError("The HubSpot export timestamp is invalid.") from exc
        matching_deals = [
            deal
            for deal in deals
            if isinstance(deal, dict) and deal.get("jira_project") == project
        ]
        if len(matching_deals) != 1:
            raise DataLoadError(
                "The HubSpot export must contain exactly one deal for {}.".format(project)
            )
        deal_id = matching_deals[0].get("deal_id")
        if not isinstance(deal_id, (str, int)) or not str(deal_id).strip():
            raise DataLoadError("The matching HubSpot deal is missing its source ID.")

        notes: List[MeetingNote] = []
        warnings: List[str] = []
        notes_dir = self.data_dir / "meeting-notes"
        if not notes_dir.is_dir():
            warnings.append("The meeting-notes folder is missing.")
        else:
            for note_path in sorted(notes_dir.glob("*.md")):
                try:
                    note = _parse_note(note_path)
                except (ValueError, OSError):
                    warnings.append(
                        "Meeting note metadata could not be read for {}.".format(
                            note_path.name
                        )
                    )
                    continue
                if note.project == project:
                    notes.append(note)

        if not notes:
            warnings.append("No readable meeting notes were found for this project.")

        try:
            jira_exported_at = datetime.fromisoformat(
                jira_export["export"]["exported_at"]
            )
        except ValueError as exc:
            raise DataLoadError("The Jira export timestamp is invalid.") from exc
        if jira_exported_at.tzinfo is None or hubspot_exported_at.tzinfo is None:
            raise DataLoadError("Source export timestamps must include a timezone.")

        return ProjectBundle(
            project=project,
            jira_export=jira_export,
            deal=matching_deals[0],
            hubspot_exported_at=hubspot_exported_at,
            meeting_notes=notes,
            warnings=warnings,
        )
