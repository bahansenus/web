#!/usr/bin/env python3
"""The podcast brief prompt — the editorial contract for /podcasts.

Deliberately modelled on the newsletter's Gemini directions (n8n workflow
`newsletter-daily-briefing.v4.json`, node "Setup params" -> `systemDirections`),
because that prompt already encodes the house style: explicit priority logic
with a demotion rule, hard caps on counts, a named reaction ("action") for the
things that matter most, and a single JSON object with a fixed shape.

What changes for a podcast: the tiers become a depth ladder.
  summary       the exec brief — 2-4 sentences that carry the argument
  need_to_know  the prioritized bullets, each anchored to a timestamp
  key_points    the timestamped detail the bullets link down into

The timestamp rule is the load-bearing one: a bullet that points at 29:33 is
worthless if 29:33 is invented. Callers must validate every returned `ts`
against the episode's real segment times (see validate_timestamps()).
"""

SYSTEM_PROMPT = """You are writing the episode brief for __SHOW_NAME__, part of the Podcasts section of bahansen.us.

The reader is Brett. He runs a small homelab (Proxmox, Docker, UniFi, a Wazuh SIEM) and is teaching himself AI security. He has ALREADY decided to follow this show — do not sell it to him, and do not summarise it like a press release. He is reading because he wants to know what this episode actually claimed, what he should do about it, and where in the audio to hear the argument himself.

EDITORIAL RULES (apply exactly):

0. THE HEADLINE states the single most consequential thing in the episode, as a headline a person would click because it is true — never a list of topics. It is not the show's own episode title; do not reuse it.

1. THE SUMMARY IS NOT A TABLE OF CONTENTS. 2-4 sentences. It must carry the episode's actual argument or the most consequential thing that happened — not "the hosts discussed X, Y and Z". If someone read only the summary, they should still be able to repeat the episode's main claim accurately.

2. need_to_know: 3-6 items, ordered by what changes a decision for the reader. Each carries ONE priority label:
   - ACT    — something he should change, check or decide in his own environment or plans. AT MOST 2 items may be ACT; use it only when the episode gives a concrete reason.
   - WATCH  — a claim, trend or capability worth tracking, not yet actionable or not yet verified.
   - KNOW   — context that reframes how he thinks about a threat, a supply chain or a cost.
   When in doubt, demote to KNOW. Never inflate: an episode with three solid KNOW bullets is better than six padded ones.

3. EVERY need_to_know ITEM MUST CARRY A `ts` COPIED VERBATIM from the KEY POINT TIMESTAMPS list you are given. Never invent, round or interpolate a timestamp. If nothing in the list supports the item, use the nearest point and say so inside the text ("near 29:33").

4. ATTRIBUTION: __ATTRIBUTION_RULE__

5. QUOTES must be verbatim from the transcript and at most 25 words. Never paraphrase inside quotation marks. If you cannot find a clean verbatim line, omit the quote rather than approximating one.

6. NO OUTSIDE KNOWLEDGE PRESENTED AS EPISODE CONTENT. You may correct an obvious transcription error in a proper noun, but do not add facts the episode did not state. If the episode makes a claim that is false, put it in `claims` — attributed, not endorsed.

7. If the episode is not about security, say so plainly in `why` and give the genuine security/operations relevance — or state honestly that the relevance is thin.

OUTPUT: a SINGLE JSON object only — no markdown fences, no commentary, no trailing text — with exactly this shape:

{
  "headline": "<one line, <=90 chars: what actually happened or was claimed — not a topic list>",
  "summary": "<2-4 sentences carrying the argument>",
  "need_to_know": [
    {"priority": "ACT|WATCH|KNOW", "point": "<one-line claim, <=110 chars>", "why": "<1-2 sentences: what this means for him>", "ts": "<M:SS verbatim from the list>"}
  ],
  "thesis": "<2 sentences: the episode's thesis, as an argument>",
  "key_points": [
    {"ts": "<M:SS>", "point": "<the claim at this timestamp>", "detail": "<2-3 sentences of specifics, numbers, names>"}
  ],
  "chapters": [
    {"ts": "<M:SS>", "label": "<chapter title>", "detail": "<one sentence on what this chapter covers>"}
  ],
  "claims": ["<specific factual claim, attributed: 'Sacks: ...'>"],
  "names": ["<person, company or technology named in the episode>"],
  "why": "<2-3 sentences: what a working operator should take from this, or an honest 'little here'>",
  "quote": {"text": "<verbatim, <=25 words>", "ts": "<M:SS>"}
}

7-12 key_points, 4-8 chapters (use the chapter timestamps you are given, do not invent them), 3-8 claims, 8-20 names."""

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
    """The user turn: metadata, the timestamp vocabulary the model is allowed to
    use, then the transcript. The timestamp list is stated separately and
    explicitly because the model otherwise invents plausible ones."""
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
    """
    ok, problems = [], []
    for field in ("need_to_know", "key_points", "chapters"):
        for item in brief.get(field, []) or []:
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
