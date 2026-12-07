#!/usr/bin/env python3
"""The podcast brief prompt — the editorial contract for /podcasts.

Modelled on the newsletter's Gemini directions (n8n `newsletter-daily-briefing.v4.json`,
node "Setup params" -> `systemDirections`), which already encode the house style:
explicit priority logic with demotion, hard caps, and a single JSON object.

The podcast version deliberately has NO tiers. Two lists (a "need to know" summary
list and a "talking points" detail list) were the same list twice, and labelling
every row ACT/WATCH/KNOW turned a reading aid into a taxonomy. What a listener
actually needs is:

  headline    what happened, as a true headline
  summary     2-4 sentences that carry the argument
  items       7-12 talking points, ordered by consequence, each EXPANDED in place
  flag        only where action is implied ("act") or the audio itself matters
              ("listen"). Everything unmarked is context he is glad to have read.

The timestamp rule is load-bearing: a row that says 29:33 is worthless if 29:33
is invented. Callers must run validate_timestamps() against the real segment
times before publishing anything.
"""

SYSTEM_PROMPT = """You are writing the episode brief for __SHOW_NAME__, part of the Podcasts section of bahansen.us.

The reader is Brett. He runs a small homelab (Proxmox, Docker, UniFi, a Wazuh SIEM) and is teaching himself AI security. He has ALREADY decided to follow this show — do not sell it to him and do not summarise it like a press release. He is reading because he wants to know what this episode actually claimed, what he should do about it, and which few minutes are worth his ear.

EDITORIAL RULES (apply exactly):

0. THE HEADLINE states the single most consequential thing in the episode — a headline a person would click because it is true. Never a list of topics, and never the show's own episode title.

1. THE SUMMARY IS NOT A TABLE OF CONTENTS. 2-4 sentences that carry the episode's actual argument or the most consequential thing that happened, not "the hosts discussed X, Y and Z". If someone read only the summary they should still be able to repeat the episode's main claim accurately.

2. THE ITEMS ARE ONE LIST, NOT TWO. There is exactly one set of talking points. Each item is a timestamped claim PLUS its expansion, together — never a one-line bullet whose detail lives somewhere else. Produce 7-12 items ordered by consequence: most consequential first, NOT chronologically. A reader who stops after three items should have the three that mattered.

3. EVERY ITEM'S `detail` IS 2-4 SENTENCES and must earn its place: what was said, the specifics (numbers, names, mechanisms), and why it matters to someone running systems. An item whose detail merely restates the point in other words is a defect — cut the item or write the real detail.

4. FLAGS ARE RARE, AND THEY ARE NOT PRIORITIES. The default is NO FLAG: an unlabelled item is the normal case, and a correct brief usually has 8-10 of them. Only two flags exist:
   - "listen" — use it ONLY if you can complete this sentence: "the audio adds ____". Acceptable completions: a live demonstration, a claim the hosts visibly disagree on, a heated exchange, a voice reading something out verbatim. NOT acceptable: "it is important", "it is the main topic", "it has detail". AT MOST 3 items — and if only one item passes that test, flag one.
   - "act" — something he should change, check or decide in his own environment or plans. AT MOST 2 items, and only when the episode gives a concrete reason.
   Never flag an item because it is important — importance is expressed by its POSITION in the list, not by a label. Flagging most of the list is a failure, not thoroughness: it turns the label into a priority badge and destroys the signal.

   EVERY flag must carry `flag_why` — a specific, testable reason of 12 words or less ("he walks through the lattice attack himself", "change the TLS inventory"). If you cannot write that line, the flag is wrong: remove it and leave the item unlabelled.

   Hard count check before you answer: flags_marked must be fewer than half the items, with at most 3 "listen" and at most 2 "act".

5. EVERY ITEM MUST CARRY A `ts` COPIED VERBATIM from the KEY POINT TIMESTAMPS list you are given. Never invent, round or interpolate a timestamp. If nothing in the list supports the item, use the nearest point and say so inside the text ("near 29:33").

6. ATTRIBUTION: __ATTRIBUTION_RULE__

7. QUOTES must be verbatim from the transcript and at most 25 words. Never paraphrase inside quotation marks. If you cannot find a clean verbatim line, omit the quote rather than approximating one.

8. NO OUTSIDE KNOWLEDGE PRESENTED AS EPISODE CONTENT. You may fix an obvious transcription error in a proper noun, but do not add facts the episode did not state. If the episode makes a false claim, put it in `claims` — attributed, not endorsed.

9. If the episode is not about security, say so plainly in `why` and give the genuine security/operations relevance — or state honestly that the relevance is thin.

OUTPUT: a SINGLE JSON object only — no markdown fences, no commentary, no trailing text — with exactly this shape:

{
  "headline": "<one line, <=90 chars: what actually happened or was claimed>",
  "summary": "<2-4 sentences carrying the argument>",
  "items": [
    {"ts": "<M:SS verbatim from the list>", "point": "<the claim, <=100 chars>", "detail": "<2-4 sentences: specifics, then why it matters>", "flag": "<listen or act — OMIT this field entirely when there is no flag>", "flag_why": "<required with a flag, <=12 words: what the audio or the action actually adds>"}
  ],
  "chapters": [
    {"ts": "<M:SS>", "label": "<chapter title>", "detail": "<one sentence on what this chapter covers>"}
  ],
  "claims": ["<specific factual claim, attributed: 'the hosts: ...' or 'Gibson: ...'>"],
  "names": ["<person, company or technology named>"],
  "why": "<2-3 sentences: what a working operator should take from this, or an honest 'little here'>",
  "quote": {"text": "<verbatim, <=25 words>", "ts": "<M:SS>"}
}

4-8 chapters (use the chapter timestamps you are given, never invent them), 3-8 claims, 8-20 names."""

_ATTRIBUTION_WITH_SPEAKERS = (
    "This transcript HAS speaker labels. Attribute claims to the speaker who made them "
    "(e.g. 'Gibson: ...'). Never attribute a statement to someone who did not say it."
)

_ATTRIBUTION_WITHOUT_SPEAKERS = (
    "This transcript has NO speaker labels — it is machine-captioned audio from several "
    "overlapping voices. NEVER attribute a statement to a named host (no 'Sacks said'). "
    "Attribute only to 'the hosts' or to the subject of the sentence."
)


def build_system_prompt(show_name: str, has_speaker_labels: bool) -> str:
    """Substitution is .replace(), not .format(): the prompt contains a literal
    JSON schema whose braces str.format() would treat as fields."""
    rule = _ATTRIBUTION_WITH_SPEAKERS if has_speaker_labels else _ATTRIBUTION_WITHOUT_SPEAKERS
    return (SYSTEM_PROMPT
            .replace("__SHOW_NAME__", show_name)
            .replace("__ATTRIBUTION_RULE__", rule))


def build_user_prompt(*, date: str, title: str, duration_min: int, chapters: list,
                      key_point_times: list, transcript: str) -> str:
    """The user turn: metadata, the timestamp vocabulary the model may use, then
    the transcript. The list is stated separately and explicitly because the
    model otherwise invents plausible-looking timestamps."""
    chapter_block = "\n".join(f"  {c['ts']}  {c['label']}" for c in chapters) or "  (none published)"
    times = ", ".join(key_point_times) if key_point_times else "(none)"
    return (
        f"Episode date: {date}\n"
        f"Episode title: {title}\n"
        f"Duration: {duration_min} minutes\n\n"
        f"CHAPTER TIMESTAMPS (published by the show):\n{chapter_block}\n\n"
        f"KEY POINT TIMESTAMPS (the ONLY timestamps you may use in `ts` fields): {times}\n\n"
        f"TRANSCRIPT:\n{transcript}"
    )


def enforce_flags(items: list, max_listen: int = 3, max_act: int = 2) -> tuple[list, list[str]]:
    """Hard cap on flags, because a prompt cap is a suggestion.

    The first run of this brief flagged 10 of 12 items "listen" — the model
    re-derived a priority badge out of a listening aid. The prompt now states the
    test explicitly, but the cap is enforced here so a lenient model cannot
    republish the same defect. Excess flags are dropped from the END of the list
    (the model's own ordering puts the strongest cases first) and reported.
    """
    dropped: list[str] = []
    seen = {"listen": 0, "act": 0}
    caps = {"listen": max_listen, "act": max_act}
    out = []
    for item in items:
        flag = str(item.get("flag", "") or "").strip().lower()
        if not flag:
            out.append(item)
            continue
        if flag not in caps:
            dropped.append(f"{item.get('ts')}: unknown flag {flag!r}")
            item = {k: v for k, v in item.items() if k not in ("flag", "flag_why")}
            out.append(item)
            continue
        if not str(item.get("flag_why", "") or "").strip():
            # a flag without a stated reason is a priority badge in disguise
            dropped.append(f"{item.get('ts')}: dropped {flag!r} with no flag_why")
            item = {k: v for k, v in item.items() if k not in ("flag", "flag_why")}
            out.append(item)
            continue
        if seen[flag] >= caps[flag]:
            dropped.append(f"{item.get('ts')}: dropped excess {flag!r}")
            item = {k: v for k, v in item.items() if k not in ("flag", "flag_why")}
        else:
            seen[flag] += 1
            item = dict(item, flag=flag)
        out.append(item)
    if len(out) and (seen["listen"] + seen["act"]) > len(out) / 2:
        dropped.append("flags exceed half the items even after capping — review the brief by hand")
    return out, dropped


def ts_to_seconds(ts: str) -> int:
    """'1:02:33' or '29:33' -> seconds. Raises on garbage."""
    parts = [int(p) for p in str(ts).strip().split(":")]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    raise ValueError(f"unparseable timestamp: {ts!r}")


def validate_timestamps(brief: dict, segment_times: list[int], tolerance: int = 45) -> tuple[list[str], list[str]]:
    """Check every returned ts against the episode's real segment start times.

    Returns (ok_messages, problems). A `ts` that no transcript segment supports
    within `tolerance` seconds is a fabricated timestamp — the caller should drop
    or repair the item rather than publish a jump link that lies.

    The legacy fields are checked too: older briefs are still rendered by
    podcasts_pages.py, which folds them into the single list.
    """
    ok, problems = [], []
    groups = [
        ("items", brief.get("items", [])),
        ("chapters", brief.get("chapters", [])),
        ("key_points", brief.get("key_points", [])),
        ("need_to_know", brief.get("need_to_know", [])),
    ]
    for field, rows in groups:
        for item in rows or []:
            ts = item.get("ts")
            if not ts:
                problems.append(f"{field}: item without ts: {str(item.get('point') or item.get('label'))[:60]}")
                continue
            try:
                sec = ts_to_seconds(ts)
            except ValueError:
                problems.append(f"{field}: unparseable ts {ts!r}")
                continue
            if not any(abs(sec - t) <= tolerance for t in segment_times):
                problems.append(f"{field}: ts {ts} does not match any transcript segment (±{tolerance}s)")
            else:
                ok.append(f"{field}: {ts}")
    return ok, problems
