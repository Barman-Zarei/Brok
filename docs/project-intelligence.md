# Project Intelligence

Brok no longer just writes code and says "done". The coding workspace runs every task through
`brok/agent/workflow.py` (`CodingWorkflow`), and **Menu → Project Intelligence…** shows the evidence.

## Workflow
1. **Inspect** the project (`detect_project`, relevance-ranked `ProjectIndex` – never the whole repository).
2. **Retrieve** only the project memories relevant to the task ([project-memory.md](project-memory.md)).
3. **Plan/act** with the agent; risky tool calls go through the approval gate ([approvals.md](approvals.md)).
4. **Verify** – the project's test command is detected (`pytest`, `unittest`, `npm test`, `cargo`, `go`, `mvn`,
   `gradle`, `make test`, or a build script), run after approval, and its real exit code and output are captured.
5. **Recover** from failures (bounded, repeat-aware), 6. **Report** honestly, 7. **Remember** failed approaches.

## Execution tracking (`brok/agent/execution.py`)
Four states are kept apart: *proposed* (requested, outcome unknown), *applied* (the tool reported success),
*executed* (a command ran; exit code known), *verified* (a test/build exit 0 **after the last change**).
Verification is `verified`, `failed`, `unverified` (changes but no check after them) or `not_applicable`. A denied or
skipped check is neither a pass nor a failure. The coding window only shows the success avatar when verification passed.

## Test verification (`brok/agent/verify.py`)
`detect_checks`, `relevant_tests` (maps changed files to test files), `run_check` (blocked/unapproved commands never
run; no `.pyc` is written, so a stale bytecode cache cannot hide a failure) and `classify_failures`, which separates
**new** failures from ones present in an optional *baseline* run (`run_baseline`). Without a baseline it says "unknown"
instead of blaming the latest change.

## Failure recovery (`brok/agent/recovery.py`)
The real error output is handed back to the model together with earlier attempts ("do not repeat them"). Each attempt is
recorded. The loop stops when `max_recovery_attempts` (default 3) is reached, when the failure fingerprint repeats after an
attempt that changed nothing, or when the same failure survives a changed strategy. Unresolved failures are reported as
such and stored as *failed approach* memories.

## Settings
`coding.verify_changes` (default true), `coding.max_recovery_attempts`, `coding.run_baseline` in `config.json`.

## Limits
Test discovery is heuristic. Only Python test files are mapped to changes (`relevant_tests`); other ecosystems run their
whole detected command. Real-project end-to-end runs were done on small fixtures, not on large repositories.
