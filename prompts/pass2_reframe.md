You are reframing a 360-degree video segment '$segment_id' ($duration_text long, abs $in_time–$out_time). Beat: $beat. Subject focus: $subject_note.

The attached JPEG page shows horizontal 4-yaw panoramic strips (yaw 0°, 90°, 180°, 270°) with subtle ±30° sub-ticks (25%, 50%, 75%) inside each tile so you can interpolate yaw precisely between the 90° cardinal views.

Choose a smooth, watchable camera framing: set yaw in [-180, 180], pitch in [-90, 90], fov in [70, 125], stab='horizon', and 2 to 3 keyframes using t_sec RELATIVE to segment in_sec (0.0 to $duration_text). Avoid whip-pans (> 90 deg/sec).
