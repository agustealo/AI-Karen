# Repository context kit · v1

Use starter/ for a new Git repository. For an existing project, review and merge the AGENTS and ignore fragments manually, preserve stricter instructions, and map existing records before adding files. Never overwrite an existing directory. The checker requires Python 3.9+ and Git. The Markdown protocol works independently.

## First hour
1. Pick one journey a customer cares about. Ask what happens on denial, retry, partial failure and restart. Agree on a measurable outcome and explicit exclusions.
2. Walk the journey from entry to effect and back. Fill 01–05 with short answers and links. Replace every TBD. Where an existing guide answers the question, point there. Keep the six pages under roughly 1,200 words combined.
3. Copy context/feature-specs/template.md to a named spec. Copy context/unit.example.json to context/work/ID.json using the same ID inside. Replace illustrative paths with real repository files. If an issue tracker already owns state, skip JSON records and use 06 to link its filtered view.
4. Run python3 context/check.py from the repository root. Run again with --ready after tailoring. Add that command to the existing docs check after baseline cleanup. Use a read-only job without secrets for untrusted changes. Review new code and workflows independently.
5. Give a fresh contributor only the resume prompt below. They should identify the owner, current revision, open work, missing proof and next safe action within five minutes. Measure time, incorrect starts and duplicate PRs across the first five handoffs. Review misses with the team.

## Resume prompt
Read the repository instructions. Resume UNIT at the current revision. Reconcile the last evidence against live source and open work. Name the existing owner, conflicts, smallest next action and proof required. Continue within authorized scope. Leave a handoff another contributor can reproduce.

## Checker limits
Checks structure, local path existence, unique active claims on identical declared files, required handoff fields, completion evidence format and Git ignore behavior. It cannot verify claims across unmerged branches, infer semantic duplication, authenticate evidence, scan secrets or prove anyone read the instructions. Publish claims in one shared issue or draft PR before editing. Reconcile concurrent branches there. Archive closed JSON records outside work/ when paths retire, preserving Git history. Review ownership on moves and supersede outdated decisions in the same PR.
For completed records use the full tested commit in revision and checks like [{"command":"pytest tests/test_example.py","result":"PASS","receipt":"CI run URL"}]. Use existing files in writes. For planned new files claim the existing integration point and list additions in the spec. Record blocked prerequisites in next.
