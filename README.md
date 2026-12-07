# Weekly status report drafts

A small FastAPI application that creates a first draft of a weekly customer
implementation report from the supplied local data pack. Every report is a
draft for a consultant to review; the application does not send reports.

## What this first version supports

- One project per request: `NHK`, `VLE`, or `KVL`.
- Reporting week 39 of 2026 only. This is the period 21–25 September 2026.
- The fact pack also identifies the following reporting period (28 September
  through 2 October 2026), so next-week actions are not confused with current
  week deadlines or later milestones.
- The source information cutoff is the earliest of the Jira and HubSpot export
  timestamps (24 September 2026, 16:00 +02:00 in the supplied pack). The
  application does not infer events or deliveries after that cutoff.
- Exactly five customer-summary lines, separate internal detail, validated
  source references, and warnings.
- Generated dates are checked against the source facts. Dates without a
  verifiable year and unsupported dates cause draft generation to fail for
  review instead of being silently accepted.
- A same-day meeting note without a time is shown as internal-review-only and
  cannot support a customer-summary date. Conflicting Jira and meeting-note
  evidence is surfaced for consultant review.

The week is intentionally limited to the data available in this case pack. A
request for another week fails clearly instead of reusing stale data.

## Setup

Use Python 3.10 or newer (Python 3.11 is recommended). From the project root:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
```

Set `GEMINI_API_KEY` in `.env` to a key from Google AI Studio. Do not commit the
`.env` file. No API key is needed to run the automated tests.

## Run

```bash
uvicorn app:app --reload
```

Open `http://127.0.0.1:8000/docs` to try the endpoint. Example:

```bash
curl -X POST http://127.0.0.1:8000/drafts \
  -H 'Content-Type: application/json' \
  -d '{"project":"NHK","reporting_week":39}'
```

The interactive API page shows the structured JSON response in your browser.
Each successful draft is also saved in two formats under `generated_reports/`:
a `.json` file containing the validated response object, and a readable `.md`
file following the reference report's section layout. The response fields
`saved_json_file` and `saved_markdown_file` give their filenames. Set
`GENERATED_REPORTS_DIR` in `.env` if you want to save drafts in a different
local folder.

The response has `status: "ready_for_review"` when a validated draft was
produced. Failures return `status: "cannot_generate"` with an error code and
message. Generated reports are saved locally for review and are never sent
automatically.

## Tests

```bash
pytest
```

The Gemini client uses `gemini-3.5-flash-lite` by default. The tests use a stub
LLM client and do not call Gemini. Gemini requests have a 90-second client timeout
and retry once after a short delay for `UNAVAILABLE` or `DEADLINE_EXCEEDED`
responses; other provider errors are returned without retrying.

## Code layout

- `app.py`: HTTP endpoint and clear API errors.
- `models.py`: validated request and response schemas.
- `data_loader.py`: local JSON/Markdown reading and project association.
- `report_generator.py`: reporting dates, cutoff, source fact pack, warnings,
  model call, and response assembly.
- `llm_client.py`: provider interface and Google Gemini implementation.
- `validator.py`: model output shape, source-reference verification, and
  generated-date checks.
- `prompts/`: generation rules kept out of the Python modules.
- `data-pack/`: supplied source records; left unchanged.
- `generated_reports/`: timestamped JSON and Markdown drafts created by
  successful requests; ignored by Git because they may contain customer
  information.

The application sends only relevant project facts to Gemini. Employee salary
samples, CRM contact details, and HubSpot internal commercial notes are
excluded. Jira current status, dated changelog activity, older meeting context,
and in-period notes are supplied separately so the model can distinguish them.
Jira activity includes issue summaries, types, phases, creations, and dated
changes. Activity without a usable timezone is excluded with a warning, and
source references are limited to records included in the fact pack.
