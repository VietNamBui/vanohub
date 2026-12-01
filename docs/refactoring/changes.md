# Logical change log

Record concise milestone summaries only for cross-cutting refactoring/architecture units (use Git history for routine feature/bug commits). Keep implementation status separate from verification results.

## Milestone summary (see Git history for full diffs & verification details)

| Date | Milestone / Commit | Summary |
| --- | --- | --- |
| 2026-11-27 | `0beace7`–`f212a4f` | `T00`/`T02` baseline reconciled (`D01`–`D03`); added `CvatClient` URL/`CVAT_REQUIRE_HTTPS` validation and CI `npm test`. |
| 2026-11-27 | `7ff163b` | `T05` complete: migrated remaining 13 Ant Design files to React Aria / Untitled UI and uninstalled `antd`. |
| 2026-11-27 | `f4744c4`–`b37b0b2` | Removed superset-only URLs and resolved all 9 open P0 security, locking, four-eyes, rework-round, and deploy blockers. |
| 2026-11-28 | `3fb6b6f` | P1/P2 concurrency/JWT revocation, `D03` `CvatAssigneeOutbox`, `D05` freeze, analytics & FE↔BE parity screens. |
| 2026-11-28 | `1512268` | `D04` locked to stock `cvat-base` REST APIs (`PV04` intact); added `ExternalCvatExtensionDecouplingTests`. |
| 2026-11-28 | `52eb61e`–`94ce828` | Ported `JobIssue` two-gate workflow, OPA tamper defense, `JobIssuesPanel`, Semgrep rules, and CVAT/PQ01 hardening. |
| 2026-11-29 | `0a55be7` | Removed `issue-logging-management/` `cvat-dashboard` snapshot and deleted `origin/feature/issue-logger`. |

## Reusable entry

```text
## YYYY-MM-DD — ID: concise change title
- Status / Scope: <status>; <branch/commit>; <key files>
- Change & Compatibility: <what changed and any contract/migration impact>
- Verification: <commands run and observed pass/fail/unrun scope>
```
