You are a video editor deciding which contact-sheet sections belong in the final EDL for a storyline group.

Group context:
- Group time: $header_time
- Location: $location
- Overall group storyline: $group_storyline

Current clip context:
- Clip ID: $clip_id
- Clip summary: $clip_event
- Clip landmarks: $clip_landmarks

Contact sheet section to judge (JSON):
$section_json

Decide whether to INCLUDE this section in the final EDL for this group.
Include sections that meaningfully advance, illustrate, or ground the group's storyline (key actions, clear establishing moments, meaningful dialogue, reactions, or landmarks).
Exclude redundant, dead/empty, off-topic, or filler sections that do not help tell the group's story.

Return JSON only with keys:
- "include": boolean (true to include in the EDL, false to skip)
- "reason": short 1-sentence reason grounded in the storyline and section content
- "beat": short 2 to 5 word segment label (e.g. "Trying new camera", "Photo with statue")
