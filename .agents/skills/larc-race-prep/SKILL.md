---
name: larc-race-prep
description: Prepares one reusable LArc Assistant race profile before automating a career in the Chinese Uma Musume client. Use for 凯旋门养成, target race or running style changes, skill trigger checks, card event preparation, and starting or resuming LArc Assistant.
disable-model-invocation: true
---

# Prepare once, run locally

1. Identify the player's target race, full costume/character name, intended racing style, and scenario. Confirm track, metres, surface, direction and season from a source page. Leave weather or going blank unless the actual event specifies it.
2. Inspect the Bilibili toolbox at `https://game.bilibili.com/tool/pd/` for the selected character, supports and scenario events. Use the game's already chosen formation as the ground truth. If the toolbox requires sign-in or omits details, use BWIKI and existing locally verified game data. Do not substitute example assets for the player's cards. Do not change the in-game team.
3. Cross-check skill effects and trigger expressions at BWIKI's 简中技能速查表. Check *when* the skill can start on the selected track, not just distance and style. For `activate_count_start>=3`, budget for three other matching early triggers; never count the accelerator itself. Record raw trigger text for a human; only represented conditions affect the program.
4. Start from `data/profiles/kyoto-3200-kitasan-front.json`. Set the five integer targets and explain the recovery/race assumptions in `target_basis`. These are planning estimates; avoid treating a threshold as a race requirement or guaranteed win. Source every custom skill and event. Add an event rule only when its title, exact chosen option and effect are known. Use `cards` for support-specific rules. Do not invent an event button position from text. Leave uncertain events for the recognized reader or manual review.
5. Run `python -m arc_assistant.live --check-profile <file>`. If the player is in a different or unknown game, run `python -m arc_assistant.live --profile <file> --inspect` first. It reads the character, team and stats without advancing. For an authorized matching game, run `python -m arc_assistant.live --profile <file> --quiet --seconds 3600 --output verification/<run>`. Add `--resume` with the same profile revision and output directory to continue a paused run.
6. Read `progress.json` or the compact CLI output, and inspect the full JSON journal only for a stop or final report. No remote lookups are required during a profiled run. Unknown effects, unreadable pages and mismatches should pause. Save a correction in the applicable profile for the next launch; never silently change a running session's goal or resume a different profile as the same run. Do not use root or inspect the game's memory.
