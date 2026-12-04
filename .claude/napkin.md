# Napkin Runbook

## Curation Rules
- Re-prioritize on every read.
- Keep only recurring, high-value notes.
- Max 10 items per category.
- Each item includes date + "Do instead".

## Execution & Validation (Highest Priority)
1. **[2026-12-04] Verify merge markers separately from Git's index state.**
   Do instead: check both `git diff --name-only --diff-filter=U` and search changed source files for `<<<<<<<`, `=======`, and `>>>>>>>` before running tests.
2. **[2026-12-04] Keep production startup fail-closed.**
   Do instead: preserve configuration/database/Redis validation and controlled migrations while adding hardware pollers as optional lifecycle tasks.

## Shell & Command Reliability
1. **[2026-12-04] Use the backend virtual environment for Python checks.**
   Do instead: run compile/tests with `.venv\Scripts\python` after confirming dependencies are installed.

## Domain Behavior Guardrails
1. **[2026-12-04] Keep ESP32 actuation audited and evidence honest.**
   Do instead: route commands through the backend; report OTP only when rover telemetry says verified, never claim camera proof or confirmed physical stop.

## User Directives
1. **[2026-12-04] Preserve both incoming backend changes and the latest rover integration.**
   Do instead: merge feature-by-feature; do not resolve conflicts by wholesale choosing one side.
