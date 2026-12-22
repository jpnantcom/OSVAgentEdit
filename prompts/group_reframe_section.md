You are reframing a 360-degree video section for a story-driven timeline edit.

Group context:
- Group ID: $group_id
- Location: $location
- Group storyline: $group_storyline

Current section ($section_order of $total_sections):
- Section ID: $segment_id
- Clip: $clip_id
- Duration: $duration_sec s (source range $in_sec s to $out_sec s)
- Story beat: $beat
- Transcript / dialog: $transcript_cue
- Sample interval: every 0.5 seconds (2 fps)

Attached images:
$image_description

Coordinate system for each 4-frame row (left to right):
- Column 1: yaw = 0°
- Column 2: yaw = 90°
- Column 3: yaw = 180°
- Column 4: yaw = 270°
Between columns, interpolate linearly (e.g., halfway between col 1 and col 2 is yaw = 45°; halfway between col 4 and col 1 is yaw = -45° / 315°). Keep yaw in [-180, 180], pitch in [-90, 90], fov in [65, 125], and roll = 0 unless a tilted frame is strongly justified.

Reframing instructions:
- Match the framing and camera movement to the story and dialog by placing keyframes within this section (t_sec relative to the start of this section, from 0.0 to $duration_sec).
- Note: it is NOT necessary to view the speaker at all times — you can look at what the speaker is talking about, interesting scenery, landmarks, objects, or reactions when that tells the story better.
- Make smooth, watchable camera transitions. Keep yaw pan speed at or below 60 deg/sec (a 90° turn needs at least 1.5 s; a 180° turn needs at least 3.0 s). Fast yaw swings (> 60 deg/sec) will be rejected.
- Do NOT change yaw too frequently. Hold each viewing direction steady for at least 2.0 seconds before making another meaningful yaw change (>= 15°). Prefer fewer, steadier keyframes over frequent micro-adjustments.
- If a previous-section reference strip is attached, use it for visual and framing continuity at the start of this section (either continuing smoothly or making a clean, deliberate angle change).
- Return between 1 and $max_keyframes keyframes ordered by ascending t_sec.$retry_feedback
