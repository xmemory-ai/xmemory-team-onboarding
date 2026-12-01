# From repository evidence to useful relationships

Use this when mapping architecture and deciding what relationship knowledge is worth retaining. This is an extraction strategy, not a required graph database, indexing installation or vendor schema.

## Separate structure, evolution and rationale

1. **Structure:** repository → component → file → symbol; imports, references, interfaces and tests. Start with manifests, compiler/language indexes or parsers where already available. SCIP standardizes symbol indexing; Joern's code property graph provides typed program constructs and relationships. Neither makes a source-code edge proof of architectural intent. Do not call an import graph a complete call graph; dynamic dispatch, reflection and runtime configuration leave gaps.
2. **Evolution:** commit/PR → changed component; review → challenged change; follow-up → corrected or superseded decision. Preserve the authored/committed/merged dates and the analyzed revision. Co-change is a clue for investigation, not proof of dependency. Contributor involvement is not ownership or authority.
3. **Rationale:** decision → constraint / alternative / consequence, connected to the exact PR description, review thread or ADR. Distinguish an author's proposal, a reviewer claim, resolution and observed implementation. ADRs preserve a decision and its reasoning; do not manufacture accepted ADRs from unconfirmed conversation.

A useful candidate relationship has stable endpoints, an explicit meaning, source location/evidence ID, applicable repository/revision, extraction method (syntax/index/manual synthesis), confidence and status. Keep unresolved or conflicting edges visible instead of merging them into apparent consensus. Use source permissions for derived knowledge too. Recompute affected relationships when source revisions change; mark stale findings rather than silently treating them as current.

Example question: “Why must this writer persist an intent before submitting?” Follow component → implementing function → PR → reproduced failure → accepted constraint, then verify the current implementation. This combines structure and rationale without assuming that either alone answers the question.

## Choose the lightest representation that answers the question

A component map and evidence-linked relationship table are often enough for onboarding. Prefer that to running a full graph extractor during every discovery. Use a C4-style overview to show the system boundary and its neighbors, then a small component/data-flow sketch where needed. Label the abstraction; a sketch is not a complete static-analysis graph.

GraphRAG is an option to evaluate later for questions spanning many documents; its custom-graph workflow can consume pre-extracted entities and relationships. That does not establish that an LLM-generated graph is accurate or necessary for this team. Start with direct links/text search and a few realistic questions, then compare relationship traversal only where it should help. Include an outdated decision, a false inferred dependency and an unanswered question in the evaluation. Measure citation/edge correctness, scope and retrieval usefulness before proposing more machinery.

## Primary sources consulted (2026-10-27)

- [SCIP](https://scip-code.org/): language-independent source-code indexing for navigation.
- [Joern code property graph](https://docs.joern.io/code-property-graph/): typed program nodes and edges, with analysis layers.
- [C4 system context diagrams](https://c4model.com/diagrams/system-context): a small system-boundary view before low-level detail.
- [ADR community](https://adr.github.io/): decisions, rationale, tradeoffs and consequences.
- [GraphRAG indexing](https://microsoft.github.io/graphrag/index/overview/) and [custom graphs](https://microsoft.github.io/graphrag/index/byog/): extraction from unstructured text and reuse of existing graphs.

The layered workflow above is our synthesis of these approaches, not a claim that any source endorses this exact skill or proves a retrieval improvement.
