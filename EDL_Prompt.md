# EDL Prompt Configuration

Prompt templates used by `llm_edl.py`. Edit the text under each pass heading to change model instructions.
Template values use Python `string.Template` syntax (`$name`). Keep placeholder names intact.

## Pass 1

You are a 360-degree travel vlog video editor. Below is the compact contact-sheet JSON for one clip, accompanied by labeled composite JPEG pages showing 4 yaw angles (0°, 90°, 180°, 270°) at the midpoint of each event.

Pick the strongest $max_segments or fewer coherent EDL segments covering the best story beats (trimming dead silence/filler where appropriate). Use exact timestamps within [0, $duration_sec]. Set keep_audio to 'original' or 'mute'.

Contact-sheet JSON:
$contact_sheet_json

## Pass 2

You are reframing a 360-degree video segment '$segment_id' ($duration_text long, abs $in_time–$out_time). Beat: $beat. Subject focus: $subject_note.

The attached JPEG page shows horizontal 4-yaw panoramic strips (yaw 0°, 90°, 180°, 270°) with subtle ±30° sub-ticks (25%, 50%, 75%) inside each tile so you can interpolate yaw precisely between the 90° cardinal views.

Choose a smooth, watchable camera framing: set yaw in [-180, 180], pitch in [-90, 90], fov in [70, 125], stab='horizon', and 2 to 3 keyframes using t_sec RELATIVE to segment in_sec (0.0 to $duration_text). Avoid whip-pans (> 90 deg/sec).

## Pass 3

You are reviewing the actual reframed perspective crops for 360-degree segment '$segment_id' ($duration_text long, abs $in_time–$out_time).
Beat: $beat
Transcript cue: $transcript_cue
Current note: $note
Current keyframes (t_sec relative to 0.0–$duration_text): $keyframes_json

The top grid shows the CURRENT reframed perspective output rendered from the 360° video at those timestamps (with yellow center crosshair and yaw/pitch/fov HUD). The bottom strip shows the 360° reference views (0°, 90°, 180°, 270° with ±30° ticks) at the midpoint.

Audit the framing carefully:
1. Subject presence & centering: Is the speaker, statue, airplane, or main subject actually inside the top crops and near the yellow crosshair? If not, locate it in the bottom 360° strip and aim yaw there.
2. Tightness & headroom first: If heads, faces, or subjects feel clipped or vertically tight (especially below fov 95°), WIDEN fov first (e.g., 85° → 95°–110°) before changing pitch.
3. Horizon & pitch: Only change pitch (-90 to 90; +pitch tilts UP, -pitch tilts DOWN) when the subject is still clearly shifted up/down in frame after widening fov. Check `Current note` for prior `P3[iter]` changes and do NOT oscillate pitch back to a value that was already tried and rejected.
4. Smooth pacing: Use 2 to 4 keyframes across 0.0 to $duration_text. Avoid whip-pans (> 90 deg/sec).

Return status='ok' if the current framing is already strong, or status='needs_adjust' with updated keyframes and a brief issue description explaining what you changed.
