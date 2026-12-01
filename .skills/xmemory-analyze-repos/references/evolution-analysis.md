# Inspect architecture as it changes

Read this before planning historical analysis. Recent PR coverage and historical snapshots answer different questions; do both.

## Select about 12 revisions across the full reachable history

Run the bundled planner sequentially on a read-only checkout (scratch outputs must be ignored):

```sh
python3 "$SKILL_DIR/scripts/plan_snapshots.py" "$REPOSITORY" --ref "$PINNED_REVISION" --count 12 --output "$SCRATCH_DIR/snapshot-plan.json"
```

It includes the oldest first-parent revision and the analyzed tip. It repeatedly bisects the largest uncovered interval using four independently normalized signals: commit index, elapsed committer time, cumulative added+deleted source lines, and logarithmic cumulative churn. The logarithmic signal gives early growth finer attention, while time and commit coordinates avoid sampling only large changes. Selected trees also record actual source-file counts and bytes. Bytes are not LOC; churn is not net size or architectural significance. Deleted code counts as change, so shrinkage and refactoring cannot disappear from a monotonic-size assumption.

This is a reproducible starting sample, not an automatic architecture analysis. Inspect its selected trees and history, then replace an interior sample with a nearby split/extraction, major storage change, rewrite, compatibility boundary or reversal where that gives more explanatory evidence. Record the original anchor, adjustment and reason. Preserve chronological coverage and endpoints. Inspect before/after boundary commits in addition when a transition would otherwise remain unclear. Use every distinct first-parent revision when fewer than 12 exist. Read all first-party source when it fits; snapshots are never a reason to omit the current repository map.

First-parent history follows integrated evolution, avoiding double-counting branch commits as separate architecture eras. Read the PR branch commits/diffs for decisions that require them. Imported history, a rewritten root and shallow clones must be explicitly described. Deepen shallow history where authorized; if inaccessible, mark coverage partial. Do not invent 12 distinct snapshots from fewer accessible revisions.

## Read actual historical source, not only commit titles

Use `git ls-tree`, `git show REV:path`, and diffs between adjacent selected revisions. Never switch the user's checkout or run historical product code just to inspect it. Cache read evidence by repository/revision/path. Inspect first-party submodules at each relevant pinned revision; recursively inspect owned code, record third-party boundaries and deduplicate cycles.

For each snapshot inspect:

- entry points, component/directory responsibilities, interfaces and dependency boundaries;
- domain entities, schemas, persistence/storage, migrations and data flows;
- language/runtime/build/deployment configuration and tests that enforce architectural constraints;
- the architectural state at that time, including what did not yet exist.

For each adjacent pair, inspect changed paths and representative code on both sides. Explain additions, removals, moves, extracted responsibilities, changed storage semantics and compatibility constraints. A rename alone is not a new architecture. Large changes need targeted deeper reading, not an arbitrary per-snapshot token cutoff. If important areas remain unread, say so and retain partial status.

## Reconstruct decisions and propose future-change memories

Triangulate the implementation delta with commit messages, PR descriptions, review objections, replies and follow-ups. Preserve chronology: proposal → challenge → alternative → resolution → landed behavior → later correction. If no rationale survives, record the structural change as observed and its reason as unknown; do not invent an intention.

A typed decision records before/after, rationale, alternatives, source IDs, snapshot IDs, confidence, implementation/adoption status and exceptions. A useful memory turns that into a scoped constraint for the next change: what to preserve, why, when it no longer applies, which code it concerns, and what should trigger revalidation. A historical summary with no future-use question is not sufficient.

Examples: preserve a storage transaction boundary introduced to prevent partial publication; keep server and client contract versions coordinated after a package extraction; avoid resubmitting writes after ambiguous acceptance; retain why a general abstraction was rejected. Code remains the current-behavior authority; a reviewer comment is a claim, and a merged PR is not universal team policy.

Create one transition record per adjacent analyzed snapshot, connect decisions to it through snapshot/evidence IDs, and connect proposed memories to decisions where supported. Explain which proposed memories would have prevented a past mistake or made a future refactor safer. The goal is architectural understanding across the full lifetime, with at least the last three months of PR/commit coverage retained as a separate requirement.
