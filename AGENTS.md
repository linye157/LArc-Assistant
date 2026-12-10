# LArc Assistant project instructions

When asked to compare competition guides, audit assets for a race, or plan warhorse builds and substitutes, read `.agents/skills/larc-competition-plan/SKILL.md` before creating a runtime profile.

When asked to prepare, start or resume a race build, read `.agents/skills/larc-race-prep/SKILL.md`. For an existing event and build, read the saved local plan and profile before new research; recheck only the gates that can change. Keep documented race and skill assumptions in a local validated profile, keep real decisions and private screenshots out of Git, and preserve saved session identity checks. Use the game's UI via the existing ADB transport; do not start a new game or move an unrelated career without the player's direction.

## Live career supervision

- After starting or resuming an authorized career, stay in the current task and supervise it through verified in-game saving. A launched process, CLI exit or pause, turn limit, skill-review gate, grade, or pending reward/factor page is not completion. Do not send a final reply or hand off a running process as done.
- Monitor compact progress and inspect the live game at meaningful checkpoints or when the runner stops. Handle verified events, skill and evolution checks, and settlement within the approved plan; then resume the same career using its original checkpoint and profile. Wait for slow transitions without replaying submitted actions. Never force a checkpoint match or start a replacement career.
- Report meaningful results or required user action, not routine polling. End supervision only after the game confirms the career is saved, the player explicitly stops it, or a concrete blocker cannot be resolved safely. For a stop or blocker, leave the game at the last verified state and record the reason and next safe step locally. Reaching a target elapsed time is not a reason to stop an authorized career.

Validate changes with `python -m unittest discover -s tests`.

## Git and privacy

- After each completed code change, run `python -m unittest discover -s tests` and review `git status --short`, `git diff --cached --name-only`, and the staged diff. Make a descriptive Git commit containing only changes for the task. Do not silently include unrelated work. Push only when requested; never force-push or rewrite history without explicit authorization.
- Before staging, put private material in ignored paths and add any new private paths or filename patterns to `.gitignore`. This includes real session logs, checkpoints, full screenshots and recordings, account or device identifiers, credentials, and personal configuration or profiles. Use `verification/` for local run output and `data/profiles/*.local.json` for private profiles. Commit only sanitized reusable examples and non-personal UI calibration crops.
- Never stage private files with `git add -f`. Confirm sensitive paths are ignored with `git check-ignore`; `.gitignore` does not protect already tracked files or erase history. If sensitive data was already tracked, stop before pushing, report the affected paths without exposing their contents, and address tracking and any credential rotation first.
