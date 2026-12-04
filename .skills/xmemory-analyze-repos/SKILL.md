---
name: xmemory-analyze-repos
description: Step 1 of xmemory onboarding. Starts a local session page where the maintainer picks or names a team, adds that team's repositories and watches each analysis step, then shows the interview on the same page. Analyzes repositories, history, PR discussions and team practices to discover architectural knowledge, consequential changes and scoped best practices worth retaining. Several teams can be onboarded at once from the same workspace. Use to onboard repositories into xmemory; xmemory-prepare-memory follows.
---

# xmemory, step 1: analyze a team's repositories in a live session

## Purpose and boundary

Prepare a maintainer to decide what an external memory service should know about the code and its best practices. Investigate before interviewing the team. Identify consequential knowledge, its sources, the tasks that need it, and how the accepted answer is established.

Spend roughly 85% of discovery and synthesis on the code: architecture, component responsibilities, languages, interfaces, data flows, environments, constraints, evolution and consequential decisions. Spend roughly 15% on contribution and review practices around that code. This is a prioritization guide, not a word-count quota. Code-derived architectural knowledge belongs here even when recoverable from source: a concise, revision-linked map can save repeated reconstruction. Ground every proposed memory category in this repository rather than filling a generic checklist.

The result is a discovery and interview package. Step 2 organizes that knowledge into a proposed agent-searchable documentation system. Do not silently choose a storage product, provision services, rewrite product documentation, install hooks or alter agent configuration during discovery.

## What belongs in the knowledge base

Look for knowledge a future contributor or agent would otherwise need to reconstruct, infer incorrectly or ask a maintainer to explain. Prefer reasons, conditions, boundaries, exceptions, rejected alternatives and process requirements over copies of source code.

Code remains authoritative about what the implementation currently does. It often does not explain why a boundary exists, whether a workaround is deliberate, which compatibility promise must survive a refactor, how to describe a PR, or what a reviewer expects. Existing authoritative documentation may already answer a question: linking it can be better than producing another copy.

Do not treat every comment as a rule, every merged change as a permanent decision, or repeated behavior as an approved convention. Distinguish source statements, observed patterns, interpretations and maintainer-confirmed guidance. Track supersession and conflicting evidence. Do not infer individual performance from review volume.

Evaluate whether the gap calls for searchable documentation, a code comment, a test, a lint rule, a template, or another small tooling change. A knowledge base is useful only when it helps a real future task. Do not promise measured productivity, token savings or correctness improvements without an evaluation.

## Run it as a live session

Discovery is driven from a local page. A small Python server (`scripts/session.py`, standard library only) serves the page, talks to it over a WebSocket, and keeps one session per team in `tmp/xmemory-analyze-repos/teams/<team>/session.json` under the coordinating workspace. You stay connected to the server through a long poll and work on whatever the page asks for, reporting every step so the maintainer sees the analysis as it happens. Resolve `SKILL_DIR` to this loaded skill and run every command from the coordinating workspace.

### Teams

Every session belongs to a team, and one server holds them all. The page at the server's root asks which team is being onboarded: the maintainer types a new team's name or picks one already started, and that team's page opens at `/t/<team>/`. Each team has its own repositories, run, scratch, interview and Start from scratch; several teams can be onboarded at once from tabs of the same browser on the same URL.

One conversation serves every team. The teams take turns: `wait` hands out the next task from the team after the one served last, so the conversation finishes a task for one team, then takes one for the next. While it works for one team the others show as queued. A second conversation started in the same workspace takes tasks from teams the first is not working on, which only makes it faster; it is never required.

A team is named by its slug (lowercase letters, digits and dashes: "Payments Platform" is `payments-platform`). Every task carries its `team` and `run_id`: keep them as `TEAM` and `RUN_ID` for that task and pass `--team "$TEAM"` to every `session.py` command about it (use the exact values in each call; shell variables may not survive between calls). The next task may belong to another team; take its values then.

### 1. Check Python, then start the session

When the user named a team and its repositories (`/xmemory-analyze-repos --team payments-platform owner/repo`, or "for the payments team"):

```sh
sh "$SKILL_DIR/scripts/start.sh" --invocation-prefix slash --team "<team name>" <repository URL or path> ...
```

Otherwise start without a team; the page asks the maintainer to name or pick one, and you take that team's work from `wait`:

```sh
sh "$SKILL_DIR/scripts/start.sh" --invocation-prefix slash
```

Use `--invocation-prefix slash` in Claude Code, Cursor and OpenCode and `dollar` in Codex. Pass repository URLs or local paths only together with `--team` (without one, `start` refuses them with exit 2): when the user gave repositories but no team, ask which team they belong to. None is fine; the maintainer can add them on the page. `start.sh` checks that Python 3.9 or newer is installed and, when it is not, prints how to install it and exits 127: tell the user exactly that and stop. Otherwise it runs `session.py start`, which:

- checks the tools. Git is required (exit 2 with install instructions when it is missing; relay them and stop). `gh` and `ssh` are only looked for until a repository is named: sign-in is checked per GitHub host, and only for the hosts the repositories name (a local checkout names its origin's), so a team on its own GitHub Enterprise Server never has github.com checked. Each such host needs a way in: `gh` signed in to it, or `ssh -T git@host` (never prompting, never editing `known_hosts`) greeting a key. When neither is, `start` exits 3, queues nothing and hands out no analysis; relay what it prints and tell the maintainer to sign in with either one. The page stays open, says the same thing, and checks again by itself every few seconds, so signing in from a terminal opens the session without a reload; its "Check again" button does the same at once. A plain `owner/repo` means the default host. A URL may name any GitHub host: a GitHub Enterprise Server, a port, an ssh alias (`git@ghe:org/repo`, resolved through `ssh -G`). Use `gh` for that repository's own host (`gh api --hostname <host>`) for pull requests, reviews and branch rules when it is authenticated there; otherwise use git and accessible pages, and record the gap. When `start` prints a `github_api` line (gh is signed in but cannot verify TLS, as in the Claude Code sandbox on macOS), or a `gh api` call fails with `x509` or `failed to verify certificate`, send the same request as `python3 "$SKILL_DIR/scripts/github_api.py" [--hostname <host>] [--paginate] <path>` (or `graphql -f query=... -F name=value`): it sends gh's own token from Python and prints the same JSON; filter it with `python3 -c` or `jq` in place of `--jq`. A host ending in `.ghe.com` is Enterprise Cloud with data residency: the script calls `https://api.<host>` with `GH_TOKEN`. Any other host is Enterprise Server (`https://<host>/api/v3`, `GH_ENTERPRISE_TOKEN`). `--paginate` joins REST pages only; passing it to `graphql` exits with an error, because that query pages with its own cursor. In such a sandbox ssh cannot reach GitHub either, so clone over HTTPS. The session's `git ls-remote` check passes a host-scoped credential helper for that repository's host only (`git -c credential.helper= -c credential.https://<host>.helper='!gh auth git-credential'`, with `:<port>` on the host when it is not 443), which needs no network and is not written into Git config; use the same helper when you clone so a private repository authenticates from the token gh already holds. Clone with the repository's `clone_url`, which the session already verified (SSH first when SSH authenticates to that host), and analyze its `default_branch`.
- starts the server once per workspace. A PID lock file (`tmp/xmemory-analyze-repos/server.pid`) keeps a second server from starting; when one is already running, `start` reuses it, with every team it holds, and adds the new repositories to the named team. Never start `session.py serve` yourself.
- reads the team's existing `session.json` when there is one, so a rerun continues that team's session: same run, same repositories, same decisions. Each team's page has a "Start from scratch" button that archives that team's session under `tmp/xmemory-analyze-repos/teams/<team>/sessions/` and begins a new run for it alone; do not delete session files yourself.
- opens the page in the browser and prints JSON: with a team, its `url` (`/t/<team>/`), `team`, `run_path`, `scratch_path` and repositories; without one, the picker's `url` and the `teams` already started. Give the user the URL in one line.

`jsonschema` (in `scripts/requirements.txt`) is needed only to render the interview; if the tools list says it is missing, ask the user to install it before the first repository finishes.

### 2. Wait for the page, act, report, wait again

```sh
python3 "$SKILL_DIR/scripts/session.py" --team "$TEAM" wait
```

`--team` names the team of the task you just finished, which releases it; the first `wait` has none. `wait` returns the next task from any team.

`wait` blocks for up to 540 seconds, so run it with a tool timeout of at least 600 seconds (for example `timeout: 600000` on the Bash tool), in the foreground. It prints one JSON task. Act on it, then call `wait` again. Keep calling it until a `finish` task ends the session; this loop is how the agent waits for the maintainer.

| `type` | What to do |
| --- | --- |
| `analyze` | Analyze `repository` (its `source`, `kind`, local `path` or `link`) into the run at `run_path`, following the discovery guidance below, and report as you go. `resumed: true` means you were already handed it before (for example in an earlier conversation): continue from what the run and scratch already hold. |
| `finalize` | The maintainer pressed Next and is watching the page wait. Complete the interview for the analyzed repositories listed in the task, reporting each step with `prepare` (see [4. Show the interview](#4-show-the-interview)), write every output below, then run `session.py report`. |
| `step2` | The maintainer asked you to run step 2. `handoff` is the full step 2 command with their decisions and their team; run `xmemory-prepare-memory` with it in this conversation, exactly as if they had pasted it. It starts by checking xmemcli; post its milestones to the page with `session.py --team "$TEAM" --run-id "$RUN_ID" note`, then call `wait` again. |
| `finish` | The maintainer is done. Reconcile `handoff` and the decisions saved in the session (`session.py --team "$TEAM" status` prints them under `session.saved`) into the canonical files as after a pasted handoff, render again with `session.py report`, run `session.py --team "$TEAM" --run-id "$RUN_ID" stop`, and report the team's outputs. `stop` releases the team and stops the server only when no other team has work left; when it names teams that keep it running, call `wait` again and keep serving them. |
| `reset` | The maintainer started this team from scratch. Stop working on the previous run (`previous_run`; keep its files) and wait again. |
| `idle` | Nothing to do for any team yet. Call `wait` again without comment. Keep calling it while the session runs, however many `idle`s come back: the page can still hand you more repositories, `step2` or `finish`, and only `stop` (or the maintainer telling you to) ends the loop. |

If `wait` fails because no server is running (the user closed it, or the machine restarted), run the start command again, which resumes every team from its `session.json`. A task whose agent stopped calling in for 15 minutes is handed out again with `resumed: true`.

Dispatched commands survive server restarts. If `finalize`, `step2` or `finish` has `resumed: true`, inspect existing outputs and continue unfinished work rather than repeating completed actions. Returning to `wait` acknowledges the previous command; publishing the report also acknowledges `finalize`.

### Respond promptly to Start from scratch

For each work task, keep its `run_id` as `RUN_ID` (use that exact value in every tool call; shell variables may not survive between calls). While analyzing or preparing the interview, check for reset between research operations and at least every 30 seconds of active work:

```sh
python3 "$SKILL_DIR/scripts/session.py" --team "$TEAM" --run-id "$RUN_ID" checkpoint
```

Run research commands through the cancellation wrapper, including clones, history queries and evidence-fetching scripts:

```sh
python3 "$SKILL_DIR/scripts/session.py" --team "$TEAM" --run-id "$RUN_ID" research -- git -C "$REPOSITORY" log -20
```

The wrapper checks the session every five seconds and stops its own command and, on POSIX, its process group after a reset, allowing five seconds for graceful termination. For other tools and synthesis, use bounded chunks and check between them; poll long-running tool calls so the next checkpoint is within 30 seconds. A cancelled wrapper exits 3; a cancelled checkpoint or update fails with a message to call `wait`. On cancellation, stop all work for that run, preserve its files, and call `wait` immediately. Do not retry the old work, mark it failed, or stop the session server. Bind progress, finish, note, report and session stop commands to the task with `--team "$TEAM" --run-id "$RUN_ID"`; the server rejects stale updates even if a repository ID is reused in the fresh run. Another team's reset never cancels your run.

### 3. Report every step

The page draws each repository's progress bar from these steps. Report a step when you start it, as its count changes, and when it ends. While a step is active, refresh its message about every 15 seconds, or sooner when the work changes meaningfully. Say what you just completed, what you are doing now, and give a rough remaining-time estimate when there is enough evidence to estimate it. Re-estimate when new evidence changes the scope. Use ranges or say that the remaining time is uncertain; never make up precision. Long research commands should emit progress while they run, not only after they finish.

```sh
python3 "$SKILL_DIR/scripts/session.py" --team "$TEAM" --run-id "$RUN_ID" progress <repository-id> <step> [--status running|done|skipped|failed] [--done N --total M] [--message "short status"]
python3 "$SKILL_DIR/scripts/session.py" --team "$TEAM" --run-id "$RUN_ID" finish <repository-id> --revision <analyzed commit> [--message "..."]
python3 "$SKILL_DIR/scripts/session.py" --team "$TEAM" --run-id "$RUN_ID" finish <repository-id> --outcome failed --message "why"
python3 "$SKILL_DIR/scripts/session.py" --team "$TEAM" --run-id "$RUN_ID" note "A line for the activity feed"
```

These are step names for `progress`, not commands: `progress <repository-id> record --status done`.

| Step | Covers |
| --- | --- |
| `access` | Reuse the local checkout read-only when the repository came with a `path`, or clone it into `<scratch_path>/<repository-id>`; record the revision. |
| `tree` | Map the current tree, components, languages and boundaries. |
| `snapshots` | Plan and analyze the lifetime snapshots; report `--done`/`--total` per snapshot. |
| `history` | Enumerate the window's commits and pull requests and summarize their descriptions; report counts as you page through them. |
| `decisions` | Deep-read the consequential pushbacks, reversals and decisions. |
| `submodules` | Inspect first-party submodules (`skipped` when there are none). |
| `review` | Detect the review process and branch rules. |
| `stats` | Count source lines and build the activity chart. |
| `record` | Merge this repository's records into the run's `discovery.json`. |

Use counts only for meaningful, named units (files, snapshots or PRs), not arbitrary batches. Report every step, each closed as done, skipped or failed with a coverage summary, and only then `finish` the repository: `finish` is refused while any step is unreported, and once finished a repository takes no more progress. Finishing is what lets the page offer the interview, so finish only after `record`, when the repository is in `discovery.json`. Completing a counted step preserves its total and displays N/N; incomplete coverage must be explicitly skipped or failed. Correct a mistaken summary by reporting that step again with the corrected counts and message, so its current summary is authoritative.

Messages are short and factual ("Read 12 of 47 pull request descriptions; about 10 minutes left in this step"); never put credentials, tokens or private excerpts in them, since the session file and page show them. Mark a repository `failed` with the reason when access fails, and continue with the next task; the maintainer can retry or remove it. Do not mark a repository analyzed before its records are in `discovery.json`.

The page sends what the maintainer adds while you work; you receive it on your next `wait`. Repositories are analyzed one at a time; a team's several repositories still form one combined investigation and one package. Different teams are separate investigations with separate packages, even when they share a repository: never carry one team's findings into another's run.

### 4. Show the interview

After Next, the maintainer waits on the page, which shows a spinner and these steps. Report each one as you start it and as it ends, with a short message as the work changes, and keep running `checkpoint` (which also tells the page the agent is alive):

```sh
python3 "$SKILL_DIR/scripts/session.py" --team "$TEAM" --run-id "$RUN_ID" prepare <step> [--status running|done|skipped|failed] [--message "short status"]
```

| Step | Covers |
| --- | --- |
| `read` | Read every analyzed repository's records in `discovery.json` and the run's notes. |
| `themes` | Find the themes and connections across the repositories. |
| `memories` | Propose the memories and their categories. |
| `questions` | Write the interview questions. |
| `write` | Write `discovery.json`, the briefing and the other outputs. |
| `render` | Reported by the server itself each time you run `report`; do not report it. |

These are step names for `prepare`, not commands: `prepare themes --status done`.

After `finalize`, render the run's `discovery.json` through the session:

```sh
python3 "$SKILL_DIR/scripts/session.py" --team "$TEAM" --run-id "$RUN_ID" report
```

The server validates and renders it with the shipped renderer, writes `report.html` into the run, and the team's page switches to the interview served live from the same script at `/t/<team>/report`. A validation error comes back to you: fix the JSON and run `report` again. On the live page every Keep / Skip / Not sure, addition and note is saved into `session.json` as the maintainer makes it, and reloading shows them again. The page knows whether its session is running: live, it can finish or hand step 2 to you; otherwise step 2 starts by copying the command into an agent; the saved `report.html` opened later pings the session and otherwise falls back to the copyable step 2 command. The maintainer can go back to the repository list, add more and press Next again, which sends another `finalize`: extend the same run.

## Scope and access

Every repository is a GitHub repository (github.com or a GitHub Enterprise Server): the analysis is built on its commits, pull requests and review exchanges, and only GitHub has the last two. Accept them on the command line and from the page; the session parses them loosely: `owner/repo` (the default GitHub host), `host/owner/repo`, an `https://`, `ssh://` or `git@host:` clone URL (a non-default port, an ssh alias), a web URL inside the repository, or an absolute path (or `~/...`) to a local checkout. A checkout stands for its GitHub `origin`: it is read in place instead of cloned, and refused when its origin is not on GitHub; relative paths are refused. A repository is queued only when `gh` or `ssh` is signed in to its host, and the session checks it with `git ls-remote` (never prompting), so every queued repository can be cloned. Every repository arrives with `host`, `name` (`owner/repo`), `link`, `https_url`, `ssh_url`, `clone_url` and `default_branch`; a checkout also carries `path` (its top-level directory) and `origin`, and its default branch is its origin's, not the branch it has checked out. Read pull requests and reviews through `gh` on that host. Use supplied context and inspect available access before asking questions. Useful optional inputs are team/product boundaries, relevant history, known pain points, interview participants, documentation locations and accessible task trackers.

Choose one coordinating workspace for the combined package. Respect an explicit output destination; otherwise use the current checkout if the intended coordinator is clear. Ask only when choosing would scatter or misplace work. Analyze several repositories as a connected system where evidence supports that relationship.

Use existing authorized access to GitHub, trackers and relevant discussions. Tracker access is helpful, not mandatory: when it exists (GitHub Issues, Jira, YouTrack, Azure DevOps, Linear or another system), read the relevant descriptions, comments, transitions, linked work items and PR references, and record pagination and coverage; when it does not, infer the likely system from ticket URLs, identifier patterns, branch names and PR templates, mark that inference tentative, and ask. Preserve the team's own words for tasks, issues, tickets, epics, statuses, components and milestones in the vocabulary; do not force one tracker's model onto another or assume a ticket key is unique across projects. Record unavailable sources and continue with available material. Do not ask for credentials in chat or contact team members without instructions. Repository access does not imply permission to copy every linked conversation into a broadly available document.

## Sequential execution in the main agent

Run the entire discovery in the main agent. Do not spawn subagents, delegate tasks to other agents, or launch agent fleets. This applies to evidence gathering, source verification, synthesis, report generation and validation, including when several repositories are supplied.

Investigate repositories and topics sequentially, completing each tool operation before starting the next. Do not fan out background jobs or parallel tool calls. Multiple repositories remain inputs to one combined investigation and package; sequential execution does not prevent tracing relationships between them.

## Keep discovery focused and fast

Start with repository instructions and architecture docs. Reuse accessible local checkouts read-only and cache fetched evidence under the run's ignored `tmp/` directory. Fetch sequentially, reuse unchanged responses and use the shipped renderer. Do not run product tests or review fleets merely to prepare an interview. Save time through reuse and concise synthesis, not by silently shortening required coverage.

## Investigate architecture and evolution first

Read [evolution-analysis.md](references/evolution-analysis.md) and analyze the repository across its full lifetime, not just its latest tree. Use the shipped `scripts/plan_snapshots.py` to select approximately 12 snapshots per repository, including first and latest revisions, with adaptive bisection across timestamps, commit indexes, source churn and logarithmic churn. Inspect actual historical source at each selected revision and compare adjacent snapshots; record architectural transitions, refactors and decisions with commit/PR evidence. Read all first-party code when small enough; otherwise cover major components at each snapshot and disclose sampling. The last-three-month PR inventory below remains mandatory alongside this lifetime analysis. Selection alone is not analysis: unfinished snapshots keep the report partial. Suggest concrete memories that explain how future changes can preserve or deliberately revise these decisions.

1. Map the entire current repository tree during onboarding, not just recently changed files. Inspect all major first-party directories, languages/toolchains, components and responsibilities, APIs, data/storage flows, deployment/environment boundaries, configuration and representative tests. Inventory generated/vendor areas and explain exclusions; entire-repository coverage does not require reading every generated file. Connect supplied repositories where evidence supports a relationship.
2. Record exact revisions and an explicit history interval ending at the investigation date and starting at least three calendar months earlier. For a younger repository, cover its entire history. Enumerate commit metadata and relevant PRs across that interval with pagination; include PRs created, updated or merged in the interval, including meaningful closed/rejected work and long-running discussions. Deduplicate results. Record query rules, dates, counts and access gaps. A shallow checkout or API limit is a disclosed coverage gap, not completed history coverage; deepen history or use authorized APIs as needed.
3. Read and summarize the available description/body of every PR in that inventory: purpose, proposed approach, architectural areas, constraints, alternatives and outcome. Mark empty/unavailable descriptions explicitly. Descriptions are essential evidence of intent; cross-check them against changes and discussion rather than treating claims as delivered behavior. Group routine changes concisely but preserve per-PR links and summaries. Do not impose a fixed recent-PR cap that truncates the three-month window.
4. Deep-read the changes and discussion for the largest architectural decisions, strongest substantive pushbacks, reversals, rejected approaches and follow-up fixes. Preserve what was proposed, why commenters objected, alternatives, resolution or remaining disagreement, and evidence of what actually landed. Select by architectural consequence, not comment count. Follow older foundational decisions beyond the window when needed to explain current code; disclose older history not examined.
5. Summarize what changes and how, migration patterns and recurring constraints. Record commit authors and PR participants as attributable evidence of involvement in components; distinguish bot activity when supported. Do not infer ownership, authority or individual performance from commit/review volume.
6. Use the smaller workflow pass to compare documented contribution/review rules with observed practice, including verification and rollout requirements. Keep architecture central in the briefing, interview and handoff.

### Include first-party submodules

Inspect `.gitmodules` and gitlink revisions in each repository and recursively in first-party submodules. Resolve relative URLs against the parent remote. Treat same-organization code developed by that organization as in scope, not as a third-party dependency to skip. Verify ownership and purpose from available evidence; a same-organization mirror can still be third-party. Record ambiguous classifications and access failures rather than silently omitting them.

For each first-party submodule, reuse a matching accessible checkout or shallow-clone into ignored run-specific `tmp/` scratch and inspect the pinned gitlink revision. Fetch that revision if absent; do not substitute the default branch. Analyze its architecture and history with the same three-month coverage requirements, deepening the shallow clone or using authorized history/PR APIs as necessary. Do not initialize or change submodules in the user's product checkout. Track parent path, resolved remote, organization, pinned revision, classification, coverage and gaps in the inventory. Deduplicate repository/revision pairs and guard against recursive cycles. Record third-party dependencies as boundaries without recursively onboarding their internals.

### Detect and confirm the review process

Make a targeted, read-only pass over contribution instructions, PR templates, `CODEOWNERS`, CI and review-bot/agent configuration, plus reviews and check results on the sampled PRs. Look for human review, AI reviewers, automated review fleets, how findings are resolved and who owns the final decision. A bot-looking account name or an AI-related file alone does not establish that AI review is active or required.

For GitHub repositories, use existing authorized access to inspect effective branch rules/rulesets and branch protection for the default or relevant target branch, including required review approvals and status checks. Keep these requests targeted; do not audit every branch or configure anything. If unavailable, record the access limitation and ask the maintainer. No visible protection response is not proof that approvals are unnecessary: rulesets, private settings and informal policy can differ.

In the briefing, the repository inventory and each repository's `workflow` block in `discovery.json` (review, checks, release), separate documented intent, configured enforcement, observed sampled practice and unknowns. The report shows that block in the overview as “How changes land here”, each line tagged with its basis and linked to its evidence, so the team sees the detected process before the interview asks whether it is right. Cover who reviews (human/AI, mandatory or advisory), approval count and eligible approvers, CODEOWNERS, whether AI reviews count as formal approvals, required checks/conversation resolution, and merge/bypass responsibility where discoverable. Distinguish an AI fleet's grade bar from GitHub's formal approval requirements; do not infer either from the other. Link concrete sources and note branch scope.

Always include a required interview question that explicitly confirms this process, even when detection finds no AI tooling. For example: “The sources suggest [observed process, with unknowns]. How does review actually work here: are human or AI reviewers required, which approvals and checks must pass, and who can merge or bypass them?” Ask what happens when AI and humans disagree, who resolves findings, and what changed the last time the process failed. Present observations as hypotheses to confirm or correct, never as completed interview answers.

If AI reviewers are present, also ask how they could consult knowledge captured while code was written: which rationale, constraints, prior clarifications or settled decisions would help, what retrieval interfaces they can use, and which resolved findings they should propose back for maintenance. Ask who may approve that feedback and what access boundaries apply. Carry these needs into the step 2 handoff; discovery does not connect reviewers to a memory service or change their configuration.

Include a linked repository name, snapshot and basic statistics in the HTML's visible overview for every repository. Measure source lines with an available counter such as cloc, separating tests/generated/vendor content and recording tool, revision, language scope and exclusions; unknown counts stay unknown. Show total snapshot-reachable commits separately from commits in the analysis window. Add a small dated activity chart (zero periods included, partial periods labeled) and a concise evidence-backed component/data-flow diagram. The renderer lays that diagram out with nodelinkviz (`nodelinkviz/`, inlined into the page): give each component a short `label` and a one-line `detail`, and each edge a `label`; `column` and `row` only place the sketch shown when the browser cannot run WebAssembly. Describe what changed with a few linked milestones. Counts are orientation, not complexity or contributor performance scores.

Read [references/repository-graphs.md](references/repository-graphs.md) when mapping relationships. Separate code-derived structure, change history and decision rationale; link them with explicit provenance and revision scope. Prefer a small useful relationship map over a speculative whole-repository knowledge graph. Do not install an indexer or choose a graph backend as part of discovery.

For each strong knowledge opportunity record:

- The observation, evidence IDs and confidence.
- A realistic future task, example search question and the essential answer.
- What is worth retaining from code or discussion, why reconstruction would be costly, and where the authoritative answer lives today.
- Applicability: component, repository, subsystem, version, environment or team practice.
- Source authority, exceptions, update triggers and who can confirm the guidance.
- Whether the knowledge already exists or must also be retained as new work happens.
- A concrete evaluation task and an interview question that could validate or reject the opportunity.

Prioritize architectural and implementation opportunities; include the smaller workflow portion when supported. For example, a retry rule may apply only to deliveries and exclude validation failures; a PR formatting rule may apply only to a particular repository's contribution workflow. Neither becomes a universal coding rule.

## Prepare the interview

The interview decides which kinds of knowledge the team’s memory should keep. It is not a fact audit. Write for the person who will run it: concrete, plain, short.

Lead with memory categories. Each category is one kind of knowledge, named as a noun phrase a maintainer would recognize. Under it list every concrete thing you propose to remember of that kind, as typed `memories` records (aim for four to eight per kind, and as many kinds as the repository supports; a thin list is the usual failure). Each proposal gets its own Keep / Skip / Not sure on the page; the kind's own buttons set them all at once, and the kind's decision is derived from its items. Each kind also asks what else belongs there, in the maintainer's words. Every proposal starts as Keep, shown muted until the maintainer touches it; the maintainer skips or defers what should not be remembered, and no freeform answer is required. The handoff says `defaults: keep` and its keep lists include the untouched proposals, so step 2 knows a keep may be a default rather than a decision. Add one check that names what you propose never to store (copies of existing docs, trace payloads, customer data, secrets) so the boundary is decided too.

A good card:

> **Which repository owns which behavior**
> Runner, server and dataset repository boundaries. · Keep all / Skip all / Not sure
> What we propose to remember:
> - The runner owns benchmark execution and reporting; the companion benchmarks repository owns datasets and scenarios. · Keep / Skip / Not sure
> - Prompt preparation and deterministic prompt scoring belong to the server. The runner uses copied contracts and API calls, never server internals. · Keep / Skip / Not sure
> Something else worth remembering in this kind? ______

A bad card: “Should future memory retain this type of knowledge: the component map?” followed by evidence IDs and three disclaimers. Nobody says that sentence aloud, the IDs cannot be clicked, and the disclaimers repeat what the page header already says once.

Write the `prompt` as the interviewer would ask it, for example “When someone adds a new scenario or backend, should memory be able to say which repository it belongs in?” Put reasoning and sources behind the card, not on it; the renderer links evidence records whose location is a URL. Keep uncertainty inside the example statements where it belongs (“current code rejects incompatible async metrics although the README describes fallback”), not in a caveat paragraph.

Candidate kinds, only when this repository supports them:

1. Components, directories, responsibilities and cross-repository or first-party-submodule relationships.
2. Languages, runtimes, toolchains and compatibility constraints.
3. Interfaces, data flows, persistence and invariants.
4. Environments, deployment topology and infrastructure boundaries.
5. Architectural decisions, rejected alternatives and the reasons behind consequential review pushback.
6. Change patterns, migrations and attributed historical context (not inferred personal ownership).
7. Scoped contribution, verification and human/AI review practices.

When the evidence raises them, the fact checks may also cover the concerns a later schema will hinge on, each as a one-line belief about this team: which things are discussed and updated independently (distinct concepts), how the same component, task or decision is recognized across systems and after a rename (identity), whether one task spans several repositories or one decision governs several components (multiplicity), which labels carry a specific meaning here and which are aliases (vocabulary; keep workflow status, decision adoption and evidential certainty apart), and how the accepted answer is established when code, tests, tickets and docs disagree (authority). Keep them few and grounded in observed examples; they inform step 2's identity, relation and enum choices without asking the maintainer to design a database.

A few things cannot be read from code: how review actually works (human and AI reviewers, required approvals and checks, who merges or bypasses), who may approve retained statements as team guidance, where the knowledge may be visible, and any contradiction the code left open. Ask those as short fact checks with a one-line `belief` and the choices “Looks right”, “Not quite”, “Not sure”. They sit after the categories, collapsed. Keep them few. Always include the review-process question, even when detection found nothing; present detected signals as a hypothesis, never as an answer. If AI reviewers are present, also ask what implementation-time knowledge they should be able to consult and what they should be able to propose back, and carry the answers into the step 2 handoff.

Give each question a stable ID, evidence references, the exact wording and conditional follow-ups. Keep on a proposal selects that thing for step 2; it does not confirm it as fact or approve policy. Proposals start as Keep; a kind is agreed when any item is kept, disagreed when every item is skipped. The fact checks have no default and stay pending until answered. Never fabricate answers. When answers arrive later, record who said what and when, keep disagreements, and update the handoff. `interview-transcript.md` holds only verbatim material and stays empty until some exists.

Keep the page plain: one disclaimer under the title, plain section names, no playful copy, no repeated caveats. Generate the HTML from `discovery.json` with the shipped renderer; never compose it by hand. Read [references/interview-format.md](references/interview-format.md) for the field definitions.

## Outputs

Write the run the session names (`run_path`; its scratch is `scratch_path`) in the coordinating workspace:

```text
output/step/xmemory-analyze-repos/<team>/<run-id>/
  briefing.md
  change-history.md
  interview-guide.md
  repository-inventory.json
  team-vocabulary.md
  evidence-index.json
  interview-notes.md
  interview-results.json
  interview-transcript.md
  discovery.json
  report.html
```

Ensure `/output/step/` is ignored before writing. Preserve existing ignore rules and add only that narrow rule if needed. Do not automatically untrack old outputs or modify analyzed product code. Keep scratch material under an already ignored directory.

- `change-history.md`: dated coverage statement, per-PR description summaries and links, consequential changes, pushbacks, decisions, participants, resolutions and remaining disagreements; connect these to components and candidate memory categories.
- `briefing.md`: architecture-first system and workflow landscape, strongest knowledge opportunities, current sources of truth, limitations and the step 2 handoff. Label observations, confirmed requirements and assumptions distinctly. Per opportunity give the observation, a future task, the essential answer and sources; maintenance triggers and evaluation tasks live in `discovery.json`, so do not repeat an identical paragraph of them under every opportunity.
- `interview-guide.md`: prioritized questions with evidence, rationale and answer prompts, usable without reopening the investigation.
- `repository-inventory.json`: repositories and revisions, complete major-component map, languages/environments, first-party submodule relationships and pinned revisions, relevant working practices, explicit history interval, enumeration/deep-read counts and remaining gaps.
- `team-vocabulary.md`: actual terms, definitions, aliases, source references and confirmation status. Do not invent controlled categories prematurely.
- `evidence-index.json`: stable evidence IDs, source location and revision/identifier, dates where available, concise supporting content and the findings or questions it supports. Separate interpretation from source statements.
- `interview-notes.md`: participants, dates, question-linked answers, examples, agreements, disagreements and follow-ups. Leave pending answers visibly pending.
- `interview-results.json`: the question/control definitions and actual answer state in the [local report format](references/interview-format.md), with attribution and open questions. Empty controls remain pending.
- `interview-transcript.md`: supplied verbatim transcript, empty before the interview; never synthesize a transcript from generated notes.
- `discovery.json`: canonical, strongly typed report following [report-json.md](references/report-json.md) and the shipped JSON Schema. Include explicit snapshot, transition, decision, evidence and memory records, plus interview state and supporting documents. Generate the HTML from this JSON; never compose HTML independently. Keep companion artifacts consistent with it.
- `report.html`: a plain, self-contained page: repository overview, what we found, the memory-category cards with per-proposal decisions, collapsed fact checks, optional exports and a copyable step 2 command that carries every decision, addition and note from the page inline, so nothing has to be attached; its YAML carries `defaults: keep`. Show the selected run path and the internal scratch path under ignored `tmp/` relative to the coordinating workspace (`output/step/...`, `tmp/...`), never absolute, so the command works from any checkout of that workspace. Include slash/dollar command switchers, defaulting to the syntax used to invoke step 1. Keep the command and its copy button always visible; served live, the page also offers "Run step 2 in the agent", which hands the same command to you as a `step2` task. Step 1 does not use xmemcli: step 2 checks that it is installed and signed in, and asks where the memory goes. The command is the `xmemory-prepare-memory` invocation followed by a YAML document: `team`, `team_name`, `run`, `scratch`, `decisions` (per kind: `keep`, `skip`, `unsure` ID lists, `also` for the maintainer's added statements, `note`), `checks` (answered fact checks) and attribution; multi-line text is carried as YAML block scalars exactly as typed, and anything not listed is pending by default. The copy button writes to the clipboard and does nothing else. Keep one collapsible full-analysis section without a redundant checkbox. Inline all styles/scripts; no server or external assets are needed.

Read [report-json.md](references/report-json.md) and populate `discovery.json`. Store the session's team, run and scratch paths and the invocation prefix in `run` (`team` is the slug, `team_name` the name as the maintainer typed it, from the task's `team_name`); choose the prefix from the harness running this skill (`slash` for Claude Code, Cursor and OpenCode; `dollar` for Codex), not from how the skill was invoked. Render with `session.py report` (above); `scripts/render_report.py "$RUN_DIR/discovery.json"` renders the same page without the live bridge when no session is running.

The renderer validates types and references before atomically writing `report.html`. It needs no neighboring discovery files. Page answers saved in the session, like browser answers, remain drafts until the maintainer finishes, hands step 2 to you or copies the command; that handoff is what counts. When it arrives, reconcile it into the canonical JSON and companion notes/results/transcript, then regenerate this selected run. Preserve other runs.


Before handoff, parse JSON, check source references where accessible, confirm revisions and coverage, verify the report includes all source artifacts and working interview/handoff controls without external assets, verify the selected prefix and the workspace-relative run/scratch paths, verify ignored output paths and inspect Git status for unintended changes. Use the shipped renderer tests when changing renderer code; do not rerun a browser/test matrix for every discovery using unchanged presentation code. Do not copy credentials or unnecessary sensitive excerpts.

Report links to the HTML report, briefing and interview guide, the central interview themes and whether answers remain pending, and suggest the next step: run `xmemory-prepare-memory` with the page's command (or its "Run step 2 in the agent" button), which needs xmemcli installed and signed in and checks that first. The session already opened its page; when the session is stopped, give the `report.html` path and the platform's open command. Discovery is complete when the curator can discuss the team's real knowledge needs and step 2 has an evidence-backed basis for organization; it does not mean a knowledge base has been built.
