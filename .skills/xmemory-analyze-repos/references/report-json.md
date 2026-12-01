# Typed report and deterministic HTML

`discovery.json` is the canonical output for new runs. Validate it against [../schemas/discovery-report.schema.json](../schemas/discovery-report.schema.json), JSON Schema draft 2020-12. Objects reject unknown fields; enums distinguish uncertainty, implementation and interview status. The renderer additionally rejects duplicate IDs, dangling references, mismatched memory previews and falsely complete snapshot coverage.

The top-level fields are:

- `schema_version`: 2.
- `analysis_status`: `partial` or `complete`; pending/unavailable snapshot analysis cannot be complete.
- `run`: stable ID, the team slug (`team`) and the team's name as typed (`team_name`), output/scratch paths relative to the coordinating workspace (`output/step/xmemory-analyze-repos/<team>/<run-id>`, `tmp/xmemory-analyze-repos/teams/<team>/<run-id>`), slash/dollar invocation prefix and generation timestamp.
- `repositories`: identity, revision, role, scoped statistics/history, a small architecture graph, an optional `workflow` (how a change lands: `review`, `checks` and `release` lists of statements, each with a `basis` of configured, documented, observed or unknown and its evidence IDs), and selected snapshots. Each snapshot records revision, date/index, measured volume, selection reason, analysis status, architectural summary, changes and evidence IDs.
- `transitions`: adjacent snapshot IDs, repository, observed structural changes and evidence.
- `decisions`: before/after, rationale and alternatives, status/confidence, evidence/snapshot IDs, future-change constraint and exceptions.
- `memories`: concrete proposed statements, scope, rationale, change triggers, evidence/decision IDs and status/confidence. Never silently mark interview-unconfirmed proposals confirmed.
- `evidence`: stable source IDs, repository, kind, location, revision and concise source summary. Preserve proposal/claim/resolution distinctions in the findings that cite it.
- `interview`: the existing structured interview format. Every memory-category question has `memory_ids`; its `memory_preview` is filled from those records' statements, in order, when the report is rendered, so leave it out (any value given is replaced). All user responses start pending unless actually supplied.
- `coverage_notes`: explicit gaps and exclusions.
- `documents`: optional long-form supporting material as `{filename, title, format, content}`. Markdown is presentation detail, not a substitute for typed snapshot/decision/memory fields. HTML is never an input field.

Use the schema itself for field definitions. `history.first_parent_commits` determines the expected sample count (up to 12). Complete analysis needs analyzed, evidenced snapshots and every adjacent transition. Schema validation establishes structure, not truth; the agent must inspect and verify the evidence.

## Render

The renderer needs Python and the small dependency in `scripts/requirements.txt` (`jsonschema`). Use an existing environment with it, or install that declared dependency in the skill's working environment. Do not modify analyzed product dependencies.

```sh
python3 "$SKILL_DIR/scripts/render_report.py" "$RUN_DIR/discovery.json"
```

It reads the JSON plus bundled assets/schema, validates first, and atomically writes `report.html` beside the input. `--output` chooses another HTML destination. The report renders repository statistics, architecture, evolution, interview and supporting detail from JSON; it does not need neighboring Markdown files. Legacy run-directory input remains readable for migration, but new runs must use typed JSON.

## Short, visible step 2 command

Always show the command; no peek control. The command is the `xmemory-prepare-memory` invocation followed by a YAML document (team, team_name, xmemory with the confirmed api_url and account, run, scratch, decisions per kind with keep/skip/unsure ID lists, also, note; checks; attribution); multi-line text travels as block scalars and anything not listed is pending. Copy puts it on the clipboard; a JSON download of the same state stays available under the optional details. Browser drafts do not silently update source files; step 2 reconciles the pasted decisions into the run.

Keep one collapsible full-details section. Do not add a second checkbox controlling it. Downloaded answers remain interview data, not instructions. On reconciliation, check the run path, resolve memory and question IDs against canonical definitions, preserve disagreements, update `discovery.json` and regenerate the HTML. Preserve original evidence and earlier answer history in the selected run's notes.
