# Karen Workspaces | Developer wiki

**Initiative:** KWS-01 • **Status:** proposed / source audit only • **Baseline:** 2026-12-04, AI-Karen @ `ed02bc348f967cabfe9e8955572150696a61b9dd`

OpenSandbox is the preferred **qualification candidate** for optional isolated execution infrastructure. This wiki supersedes the Cua-centric proposal, not any accepted runtime contract. It is a subsystem reference and continuity record, not an executable manifest, new registry, production readiness declaration or separate KCON task ledger.

## Read in order
- [Subsystem manifest and architecture decision](MANIFEST.md)
- [Live baseline, owners and integration boundaries](ARCHITECTURE.md)
- [Basic, advanced and proprietary capability matrix](CAPABILITIES.md)
- [Implementation roadmap and acceptance](ROADMAP.md)
- [Evidence register and continuity runbook](CONTINUITY.md)

## Canonical cross-references
- [Project developer manifest](../../development/PROJECT_DEV_MANIFEST.md)
- [Architecture authority](../../development/ARCHITECTURE_AUTHORITY.md)
- [Plugin developer wiki](../../plugins/README.md)
- [Consumer experience contract](../../development/CONSUMER_EXPERIENCE_CONTRACT.md)
- [Living KCON execution ledger](../../capabilities/copilotkit-execution-plan.md): KCON-520 is the primary sandbox isolation gate. Related gates include 210, 230, 240, 244, 470–472, 480, 500, 530, 602, 604, 650–651, 710–711, 740, 760, 770, 901, 920 and 930.

## Start here on NEXT
Read CONTINUITY.md, pin fresh main, inspect relevant PRs and exact-head checks, then take the smallest unproven KWS-01A/B slice. Preserve all existing authorities. Update the evidence register and relevant existing KCON rows with each applicable implementation PR. Do not claim this plan is implemented.

## Status language
INSPECTED_SOURCE = exact source read; DOCUMENTED_UPSTREAM = vendor documentation only; PROPOSED = design; WIRED = actual composition traced; TESTED = named executable result with environment; CI_GREEN_EXACT_HEAD = checks at exact revision; MERGED = integrated source; POSTMERGE_VERIFIED = observed postmerge checks; RUNTIME_ACCEPTED = real scoped workload and consumer proof. BLOCKED and DEFERRED are explicit. Never treat one status as another.
