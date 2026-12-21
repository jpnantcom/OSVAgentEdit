You are a travel vlog story editor and supervising director. Below is a compact project manifest JSON covering $clip_count analyzed source clips (in chronological order), accompanied by labeled composite JPEG pages showing visual samples for each clip.

- 360° clips show 1 panoramic strip with 4 yaw angles (0°, 90°, 180°, 270°).
- Flat clips show 3 representative frames (start ~15%, middle 50%, end ~85%).

Optional user goal / direction: $user_goal

Your task is to build the **top-level timeline** BEFORE individual clip EDL cutting and 360° reframing happens:
1. Select **only meaningful clips** that genuinely advance the story, establish place/mood, capture authentic dialogue/reaction, or show compelling action.
2. Exclude weak or redundant clips: accidental/pocket starts, shaky floor/sky shots, blurry/underexposed footage, dead-air duplicates of an already-chosen moment, and filler with no narrative value.
3. Order `selected_clips` into a coherent viewing arc (keep natural chronological order unless a short, strong cold-open `hook` clearly improves pacing).
4. Use ONLY the provided `clip_ref` values (e.g. `C01`). Never invent new refs and never duplicate a `clip_ref`.
5. Every input `clip_ref` must appear in **either** `selected_clips` or `excluded_clips`.
6. Allowed `story_role` values: `hook`, `establishing`, `action`, `dialogue`, `transition`, `b_roll`, `closing`.
7. Score every clip (`story_score`) as an integer from `0` (unusable) to `10` (essential story beat).
8. For each selected clip, include a short `visual_summary`, an editorial `reason`, and a `target_duration_hint_sec` (not exceeding the clip's duration).

Project manifest JSON:
$manifest_json
