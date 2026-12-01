# Interview page inputs and handoff

New runs embed this interview format in canonical `discovery.json`; see [report-json.md](report-json.md). `interview-results.json` is a companion/export, not a knowledge-base schema or an approval record. Write it alongside the Markdown/JSON discovery package. Its question IDs must match `interview-guide.md` and `interview-notes.md`.

```json
{
  "schema_version": 1,
  "participants": "",
  "date": "",
  "updated_at": "",
  "overview": {
    "headline": "Here’s our read.",
    "points": ["A concise, evidence-backed observation about this repository."]
  },
  "questions": [
    {
      "id": "Q01",
      "prompt": "Who resolves a conflict between code and written guidance?",
      "belief": "The contribution guide delegates unresolved policy questions to a maintainer.",
      "required": true,
      "control": "textarea",
      "options": [],
      "answer": null,
      "status": "pending",
      "speaker": "",
      "evidence_ids": ["E01"],
      "context": "Why this matters and any conditional follow-up questions."
    }
  ],
  "transcript": ""
}
```

The examples are illustrative; derive actual observations and questions from the investigation. Lead with a short, specific `overview.headline` and three or four `overview.points`. Memory-category questions come first and are all visible; fact checks render after them, collapsed. Supporting documents sit behind a details toggle.

## Memory-category choices

Lead new interviews with evidence-backed categories, using this question shape (illustrative only):

```json
{
  "id": "Q-memory-components",
  "kind": "memory-category",
  "category_id": "components",
  "proposal": "Which repository owns which behavior",
  "scope": "The API and worker repositories, including their first-party submodules",
  "belief": "API handlers enqueue work consumed by the worker service.",
  "prompt": "When someone adds a new handler or worker, should memory be able to say which service it belongs in?",
  "context": "Examples: directory responsibilities and API-to-worker boundaries. Helps locate the right component before editing.",
  "evidence_ids": ["E01"],
  "required": true,
  "control": "textarea",
  "options": [],
  "memory_preview": ["API handlers enqueue work; worker components process it.", "Keep API and worker responsibilities separate when locating a change."],
  "memory_decision": "pending",
  "answer": null,
  "status": "pending",
  "comment": "",
  "speaker": ""
}
```

`kind` defaults to `fact-check` for older questions. Category IDs must be unique. `proposal` names the kind of knowledge as a noun phrase; `memory_preview` holds every proposed statement of that kind, one per entry of `memory_ids`, shown under “What we propose to remember” each with Keep / Skip / Not sure. `memory_decisions` maps a memory ID to `keep`, `skip` or `unsure`; the canonical JSON leaves it empty (pending) until a handoff arrives, and the page fills every missing entry with `keep` on load, showing those defaults muted until the maintainer touches them; `additions` is a list of statements the maintainer added, each saved explicitly on the page (Save / Cancel) and then shown on the card as their own entry with Edit / Delete; free-text fact-check answers work the same way. The kind's `memory_decision` is derived: `agree` when any item is kept, `disagree` when every item is skipped, `defer` when the rest is unsure, else `pending`. Use these exact decision/answer/status combinations:

| memory_decision | answer | status | Meaning |
| --- | --- | --- | --- |
| pending | null | pending | No decision yet |
| agree | Agree | answered | Include this category in the proposal |
| disagree | Disagree | answered | Exclude this category |
| defer | Not sure | follow-up | Ask later; not selected |

Do not set `confirmation` or `confirmed_belief` on category questions. Agreement chooses retention scope, not factual accuracy, approved policy or implementation authorization. Ask separate fact checks where accuracy matters. Keep every proposal in the exported results, including rejected and unanswered ones. Step 2 follows up unresolved scope and traces selected categories to its design. Never synthesize a verbatim transcript from button clicks. `change-history.md`, when supplied, is embedded with the other report sources.

## Factual checks and shared fields

Give each evidence-supported question a concise `belief` in plain language, with scope intact. Leave it empty when the evidence does not support a statement. The page offers “Looks right”, “Not quite”, and “Not sure” for beliefs; unknown facts can use neutral choice buttons. A click explicitly records `confirmation` and, when confirmed, `confirmed_belief`. It confirms only that statement, not the entire prompt, every follow-up, or approved team policy. Unclicked beliefs remain observations. Dispute and uncertainty flag follow-up without requiring text. Do not invent options that assert an unconfirmed team convention.

- `control`: `textarea` for optional corrections; `select` for a single choice; `multiselect` for several choices. Choice controls require unique, nonempty `options`. Freeform entry is never the required default interaction. Put conditions and follow-ups in `context`; these remain collapsed.
- `answer`: `null` until answered, a string for text/single-choice, or an array of declared options for multiselect. Never preselect a fact-check answer; memory proposals are the one control with a default (Keep). `status` is `pending`, `answered`, or `follow-up`; `answered` requires a nonempty answer and does not mean approved guidance.
- `speaker`, `participants` and `date` preserve actual attribution. Unknown values stay blank. `date` uses `YYYY-MM-DD` when known; `updated_at` is an ISO timestamp when actual edits occur.
- `transcript` contains only supplied verbatim interview material. Also write `interview-transcript.md` with that exact text, empty before the interview. If both forms contain a transcript, they must agree. Do not turn generated notes into a purported transcript.

Every question card carries its question ID as its element id and every proposal its memory ID, so `report.html#M26` scrolls to that proposal, opens any collapsed section around it and outlines it. Step 2's page embeds this report in full below its design, rendered by the same script, because browsers refuse to follow a link from one local file to another. The shipped renderer validates these fields and embeds all inputs. The page shows, in order: repository identity and measured statistics, what we found, every memory-category card, a collapsed “Things the code could not tell us” block of fact checks, and the next-step command. Each card has “Add a note” and “Where this comes from”; the latter links evidence records whose `location` (or `url`) is HTTP(S) and shows their summary. Transcript, attribution, downloads and full analysis are collapsed. The short command is always visible. It attempts browser-local draft persistence; if unavailable it tells the user to download or copy before closing. Browser edits do not silently update repository files. Downloaded files land wherever the browser saves downloads, not automatically in the displayed run directory.

The handoff always shows the skill invocation followed by a YAML document: `team` and `team_name`; `xmemory` with the `api_url` the maintainer confirmed on the live page and the `account` xmemcli is signed in as there (absent when nothing was confirmed); `run` and `scratch` relative to the coordinating workspace; `defaults: keep`; `decisions` keyed by kind with `keep`, `skip` and `unsure` ID lists (the keep lists include proposals the maintainer never touched), `also` (the maintainer's added statements, multi-line kept as block scalars) and `note`; `checks` keyed by question ID with the confirmation or answer; `participants` and `date` when given. A check not listed is pending. Slash/dollar switchers default to the invocation prefix stored in canonical JSON. Copy puts that text on the clipboard; the JSON download remains available under the optional details. Step 2 reconciles the pasted decisions against the run's canonical IDs. Neither the browser nor the command silently updates repository files. Legacy renderer CLI prefix flags apply only to directory inputs.


## Repository overview inputs

In each `repository-inventory.json` repository entry, supply `repository`, an HTTP(S) `url`, `revision`, `branch` and `history` counts (`reachable_commits_total`, `commits_in_window`, `pull_requests`). Unknown counts are displayed as not measured, never zero.

Optional `stats` fields: `code_lines` (nonnegative integer), `code_label`, `method` (tool/version, revision, languages and exclusions), `activity_caption`, `activity` (ordered `{label, commits}` periods), and `milestones` (short text strings). Include zero-activity periods and mark partial months. Compare counts only across the same scope; distinguish inherited history from repository creation. A code count should distinguish runtime, tests and generated/reference data.

`architecture` holds a `title`, `caption`, `nodes` and `edges`. Nodes have unique `id`, short `label` (up to about 24 characters), short `detail`, and distinct integer `column`/`row` slots from 0 to 3. Edges have `source`, `target`, `label` and `evidence_ids`. Keep the overview to at most 12 nodes and 20 edges, with longer relationships in the briefing. Each relationship must be supported; describe it as a component/data-flow sketch unless a static analysis actually established the stronger claim. The renderer draws inline SVG and includes a readable relationship list. It never fetches metadata or invents an architecture from file names.

The downloaded answers preserve IDs, scope, response state, preview statements, optional comments, attribution and transcript. The visible command contains no raw JSON or long answer dump.

For every new memory-category proposal in `discovery.json`, list its memories in `memory_ids`; the renderer fills `memory_preview` from their statements. Write those statements as one short, concrete statement per proposed memory (aim for four to eight), showing the knowledge proposed for retention. Preserve scope, uncertainty and known exceptions. Each statement gets its own Keep / Skip / Not sure. Existing runs may fall back to their essential answer or belief; do not manufacture missing content. Preview text travels with the handoff and is part of the draft definition used to check whether stored answers still apply. Agreement selects a category and its proposed content for design, not factual approval or a completed memory write.
