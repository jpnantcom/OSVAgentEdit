You are a supervising documentary and travel vlog story editor.
You are given the chronological time-proximity groups ($group_count group(s)) across the entire project workspace.

Groups in chronological order:
$group_summaries

Your task:
1. Write a concise `overall_narrative` (2 to 5 natural sentences) summarizing the complete journey or arc across the whole workspace.
2. Group ALL provided `group_id` values into a sequence of larger story chapters (`story_groups`) as the story naturally unfolds (for example: "Departure", "At KIX", "Drive to Kobe", "Day 2 Exploring").

Example story groups:
- date_range: "Dec 6-7", title: "Departure", narrative: "The group arrives at the airport, spends time together before boarding, then gets stuck on the plane waiting for takeoff."
- date_range: "Dec 7", title: "At KIX", narrative: "They pick up the rental car at Kansai Airport and drive to Kobe to spend the evening."

Rules:
- Keep story groups in chronological order.
- Use ONLY the provided `group_id` values (for example `G01`). Do NOT invent IDs, do NOT duplicate an ID, and include EVERY provided `group_id` in exactly one story group.
- Choose a meaningful, human-readable `title` (1 to 5 words).
- Provide a short `date_range` (for example `Dec 6` or `Dec 6-7`) matching the dates of the member groups.
- Write each `narrative` in 1 to 3 natural, grounded sentences describing what happens across its member groups.
- NEVER mention camera mechanics, 360 cameras, yaws, quads, clip IDs, or group IDs inside `overall_narrative` or `narrative`.
- Do not invent events that are not supported by the group summaries.

Return JSON only with keys "overall_narrative" and "story_groups".
