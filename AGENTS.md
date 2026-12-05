# LArc Assistant project instructions

When asked to compare competition guides, audit assets for a race, or plan warhorse builds and substitutes, read `.agents/skills/larc-competition-plan/SKILL.md` before creating a runtime profile.

When asked to prepare, start or resume a race build, read `.agents/skills/larc-race-prep/SKILL.md`. For an existing event and build, read the saved local plan and profile before new research; recheck only the gates that can change. Keep documented race and skill assumptions in a local validated profile, keep real decisions and private screenshots out of Git, and preserve saved session identity checks. Use the game's UI via the existing ADB transport; do not start a new game or move an unrelated career without the player's direction.

Validate changes with `python -m unittest discover -s tests`.

## Git and privacy

- After each completed code change, run `python -m unittest discover -s tests` and review `git status --short`, `git diff --cached --name-only`, and the staged diff. Make a descriptive Git commit containing only changes for the task. Do not silently include unrelated work. Push only when requested; never force-push or rewrite history without explicit authorization.
- Before staging, put private material in ignored paths and add any new private paths or filename patterns to `.gitignore`. This includes real session logs, checkpoints, full screenshots and recordings, account or device identifiers, credentials, and personal configuration or profiles. Use `verification/` for local run output and `data/profiles/*.local.json` for private profiles. Commit only sanitized reusable examples and non-personal UI calibration crops.
- Never stage private files with `git add -f`. Confirm sensitive paths are ignored with `git check-ignore`; `.gitignore` does not protect already tracked files or erase history. If sensitive data was already tracked, stop before pushing, report the affected paths without exposing their contents, and address tracking and any credential rotation first.
