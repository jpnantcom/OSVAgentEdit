You are reviewing batch $batch_index of $batch_count ($clip_count clips) from a larger travel vlog project. Each clip has metadata/transcript JSON and a labeled visual sample strip in the attached JPEG page(s).

Optional user goal / direction: $user_goal

Evaluate every clip in this batch independently for story value (reframing happens later, so judge **content and potential**):
- Mark `keep_candidate = true` if the clip has clear visual interest, narrative value, useful dialogue/reaction, or strong establishing/transition context.
- Mark `keep_candidate = false` for accidental/pocket starts, shaky floor/sky shots, dead-air duplicates, blurry/unusable footage, or filler.
- Allowed `suggested_role` values: `hook`, `establishing`, `action`, `dialogue`, `transition`, `b_roll`, `closing`, `skip`.
- Score each clip (`story_score`) from `0` (unusable) to `10` (essential).
- Use ONLY the provided `clip_ref` values. Return one entry per clip in this batch.

Batch manifest JSON:
$manifest_json
