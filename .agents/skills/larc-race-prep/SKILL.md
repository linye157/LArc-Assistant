---
name: larc-race-prep
description: Prepares a reusable LArc Assistant race profile and executes or resumes a saved build in the Chinese Uma Musume client. Use for 凯旋门养成, target race or running style changes, skill trigger checks, card event preparation, and starting or resuming LArc Assistant.
disable-model-invocation: true
---

# Phase 2: Run the saved build

**Start from the saved plan if one exists.** Read the approved recipe in `verification/<event>/plan.md` (or its local handoff) and its `data/profiles/*.local.json` first. Do not replay guide videos or redo the roster audit for the same unchanged build. Recheck only the active career, rental availability, TP, entry aptitude/compatibility, and actual formation. If a rental is unavailable, use the recorded fallback or reopen just that decision.

## Prepare a profile only if missing or the build changed

1. Identify the player's target race, full costume/character name, intended racing style, and scenario. Confirm track, metres, surface, direction and season from a source page. Leave weather or going blank unless the actual event specifies it.
2. Inspect the Bilibili toolbox at `https://game.bilibili.com/tool/pd/` for the selected character, supports and scenario events. Use the game's already chosen formation as the ground truth. If the toolbox requires sign-in or omits details, use BWIKI and existing locally verified game data. Do not substitute example assets for the player's cards. Do not change the in-game team.
3. Cross-check skill effects and trigger expressions at BWIKI's 简中技能速查表. Check *when* the skill can start on the selected track, not just distance and style. For `activate_count_start>=3`, budget for three other matching early triggers; never count the accelerator itself. Record raw trigger text for a human; only represented conditions affect the program.
4. Start from `data/profiles/kyoto-3200-kitasan-front.json`. Set the five integer targets and explain the recovery/race assumptions in `target_basis`. These are planning estimates; avoid treating a threshold as a race requirement or guaranteed win. Source every custom skill and event. Add an event rule only when its title, exact chosen option and effect are known. Use `cards` for support-specific rules. Do not invent an event button position from text. Leave uncertain events for the recognized reader or manual review.

## Launch, resume, or stop

1. Run `python -m arc_assistant.live --check-profile <file>`. Inspect the game without advancing. Stop if it shows an unrelated career; for a matching in-progress career, use the existing checkpoint instead of starting another. Treat a reward or factor screen as pending settlement, not a training turn or a finalized career.
2. For an explicitly authorized new career, follow the saved recipe via ADB. If necessary, use a candidate ID from the toolbox in 菜单 → 好友 → 搜索 ID, and follow only as needed for the rental. Verify the actual rental in game; refresh the list if a confirmed follow is absent. Confirm all six cards, both parents, costume, scenario, tactic, starting aptitude, TP and any loan cost before committing. Do not enable double-TP extras, unlock, upgrade, refill or retry unless authorized.
3. At the career home screen, run `python -m arc_assistant.live --profile <file> --inspect --output verification/<run>` to read the actual costume, deck and turn. For a verified new career, run `python -m arc_assistant.live --profile <file> --quiet --seconds 3600 --output verification/<run>` with a new run folder. For a verified paused career, add `--resume` with its original folder and profile revision. Compare OCR mismatches with actual UI evidence; never edit a checkpoint to force a match. Use `--refresh-profile` only for verified compatible corrections supported by the CLI.
4. Follow `progress.json` or compact CLI output. Pause on unknown effects or unreadable pages. Read 「选项效果」 before making a manual choice; if it advances the screen, return to the verified career home before resuming when possible. Do not bypass verification on unknown result pages. No remote lookups are required for ordinary profiled turns. Do not use root or inspect game memory.
5. On a stop request, stop the runner (F8 if needed), verify it is not active, and make no further game selections or purchases. Save the last verified page, turn, skill/aptitude evidence, visible result, and next safe action to the local handoff. An observed grade is not finalization if factors or another confirmation are pending. Do not start the next build after a stop without fresh direction.
