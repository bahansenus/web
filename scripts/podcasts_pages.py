#!/usr/bin/env python3
"""Podcast section builder — /podcasts.html (landing + roster) and
/podcasts/<show>-<date>.html (one page per episode brief).

Content contract (all under content/podcasts/):

  shows.json                  the roster: slug, name, hosts, cadence, links,
                              transcript strategy, "why this show"
  <show>-<date>.json          one episode brief:
                                {show, date, headline, thesis, duration_min,
                                 video_url, key_points[{ts,point,detail}],
                                 chapters[{ts,label,detail}], claims[], names[],
                                 why}

Raw transcripts (once the fetch pipeline lands) go in content/podcasts/_raw/ and
are never rendered: only *.json at the top of content/podcasts/ is read here, and
the renderer never copies content/ into _site/.

This module is additive by design. It touches no briefing, article, history or
feed code — the only shared surface is the nav/footer fragment in site_parts.py.
Nothing is emitted when there are no shows, so a missing roster degrades to "no
podcast section" rather than a broken build.
"""
import json
import re
from datetime import datetime
from pathlib import Path

# ---------------------------------------------------------------- templates --

LANDING = """{head}
{nav}
  <main class="container">
    <section class="briefing-header">
      <h1>Podcasts</h1>
      <p style="color:var(--text-dim);">The shows I keep up with, briefed. Each episode gets one page: the
      argument it made, the points worth keeping with their timestamps, and what it means if you run systems
      for a living. I don't republish anyone's transcript — the brief links to the episode instead.</p>
    </section>
{episodes}
    <h2>Shows</h2>
    <div class="briefings-list">
{shows}
    </div>

    <h2 style="margin-top:40px;">What's in a brief</h2>
    <ul class="pod-whatsin">
      <li><strong>The thesis</strong> — the argument of the episode in two sentences.</li>
      <li><strong>Key points with timestamps</strong> — so you can jump to the part worth hearing.</li>
      <li><strong>Chapter by chapter</strong> — the show's own chapter markers, with a line on each.</li>
      <li><strong>Claims to watch</strong> — specific factual claims, attributed, that you can check.</li>
      <li><strong>Names</strong> — people and companies named, for anyone searching later.</li>
      <li><strong>Why it matters here</strong> — the practical read for a small lab or a working operator.</li>
    </ul>
    <p class="pod-note">Briefs are written from the episode's transcript. Security Now publishes an official
    speaker-labelled transcript; All-In and Paul's Security Weekly appear on YouTube only, so their text is
    auto-captioned and proper nouns are occasionally wrong. Quotes are never attributed to a speaker unless
    the transcript labels them — four hosts talking over each other cannot be separated from captions alone.
    To be explicit: I do not publish anyone's transcript, only my own summary of it, with a link to the source.</p>
  </main>
{footer}
</body>
</html>
"""

EPISODES_SECTION = """    <h2>Latest briefs</h2>
    <div class="briefings-list">
{cards}
    </div>"""

EPISODE_CARD = """      <div class="card">
        <div class="date">{date_label} · {show_name}</div>
        <h3><a href="podcasts/{filename}">{headline}</a></h3>
        <p>{thesis_short}</p>
      </div>"""

SHOW_CARD = """      <div class="card pod-show">
        <div class="date">{cadence}</div>
        <h3><a href="{site}">{name}</a></h3>
        <p>{why}</p>
        <div class="pod-links">{links}</div>
      </div>"""

EPISODE_TEMPLATE = """{head}
{nav}
  <main class="container">
    <section class="briefing-header">
      <a href="../podcasts.html" class="back">← All podcast briefs</a>
      <div class="date" style="font-family:var(--mono);font-size:.8rem;color:var(--text-dim);margin-bottom:10px;">
        {show_name} · {date_label}{duration}</div>
      <h1>{headline}</h1>
      <div class="meta muted">{source_link}</div>
    </section>

    <div class="briefing-body">
      <div class="pod-summary">{summary}</div>
{quote}
      <h2>What you need to know</h2>
      <ul class="pod-ntk">
{need_to_know}
      </ul>

      <h2>Talking points</h2>
      <p class="pod-hint">Every item below is timestamped — the bullets above jump to the one that backs them.</p>
      <ul class="pod-kp">
{key_points}
      </ul>

      <h2>Chapter by chapter</h2>
      <table class="pod-chapters">
{chapters}
      </table>

      <h2>Claims to watch</h2>
      <ul class="pod-claims">
{claims}
      </ul>

      <h2>Names</h2>
      <ul class="pod-chips">
{names}
      </ul>

      <h2>Why it matters here</h2>
      <p class="pod-why">{why}</p>
    </div>
  </main>
{footer}
</body>
</html>
"""


# ------------------------------------------------------------------ helpers --

def _short(text: str, limit: int = 190) -> str:
    text = re.sub(r"\s+", " ", (text or "")).strip()
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return cut + "…"


def _label(date_str: str) -> str:
    try:
        return datetime.strptime(date_str, "%Y-%m-%d").strftime("%b %-d, %Y")
    except Exception:
        return date_str


def load_roster(content: Path) -> list:
    path = content / "podcasts" / "shows.json"
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text())
    except Exception as exc:  # pragma: no cover
        print(f"  SKIP podcast roster (bad JSON): {exc}")
        return []
    return data.get("shows", []) or []


def load_episodes(content: Path) -> list:
    """Episode briefs are top-level <show>-YYYY-MM-DD.json files. _raw/ and
    shows.json are excluded by construction."""
    episodes = []
    for f in sorted((content / "podcasts").glob("*.json")):
        if f.name == "shows.json":
            continue
        m = re.search(r"(\d{4}-\d{2}-\d{2})", f.name)
        if not m:
            continue
        try:
            data = json.loads(f.read_text())
        except Exception:
            print(f"  SKIP podcast brief (bad JSON): {f.name}")
            continue
        data.setdefault("date", m.group(1))
        data.setdefault("slug", f.name[: -len(".json")])
        data["_filename"] = f"{data['slug']}.html"
        episodes.append(data)
    episodes.sort(key=lambda e: e.get("date", ""), reverse=True)
    return episodes


def _anchor(ts: str) -> str:
    """'1:23:59' -> 't-1-23-59' — a stable in-page anchor for a timestamp."""
    return "t-" + str(ts or "").replace(":", "-").strip("-")


def _video_at(video_url: str, ts: str) -> str:
    """Deep link into the video at a timestamp, when the ts parses."""
    if not video_url or not ts:
        return ""
    parts = [int(p) for p in str(ts).split(":") if p.isdigit()]
    if not parts:
        return ""
    sec = 0
    for p in parts:
        sec = sec * 60 + p
    joiner = "&" if "?" in video_url else "?"
    return f"{video_url}{joiner}t={sec}"


def _render_episode(ep: dict, show_name: str, site_parts, seo) -> str:
    filename = ep["_filename"]
    video = ep.get("video_url", "")

    # A need_to_know timestamp is only a legal *anchor* if a talking point owns it.
    # The model is given a timestamp vocabulary wider than the key points, so a
    # bullet can legitimately cite a time with no row to jump to — in that case
    # print the time and drop the link rather than shipping a dead fragment.
    anchors = {_anchor(p.get("ts", "")) for p in ep.get("key_points", [])}

    need_rows = []
    for n in ep.get("need_to_know", []):
        anchor = _anchor(n.get("ts", ""))
        at = _video_at(video, n.get("ts", ""))
        listen = f' · <a href="{at}">▶ listen</a>' if at else ""
        linkable = anchor in anchors
        jump = (f'<a href="#{anchor}">→ {n.get("ts", "")}</a>' if linkable else f'→ {n.get("ts", "")}')
        title = (f'<a href="#{anchor}">{n.get("point", "")}</a>' if linkable else n.get("point", ""))
        need_rows.append(
            f'        <li><span class="prio {str(n.get("priority", "KNOW")).lower()}">'
            f'{n.get("priority", "KNOW")}</span><div>'
            f'<strong>{title}</strong>'
            f'<p>{n.get("why", "")}</p>'
            f'<span class="jump">{jump}{listen}</span></div></li>'
        )
    need = "\n".join(need_rows) or '        <li><div><p>No points recorded.</p></div></li>'

    key_points = "\n".join(
        f'        <li id="{_anchor(p.get("ts", ""))}"><span class="ts">{p.get("ts", "")}</span><div>'
        f'<strong>{p.get("point", "")}</strong>'
        f'<p>{p.get("detail", "")}</p></div></li>'
        for p in ep.get("key_points", [])
    ) or "        <li><p>No key points recorded.</p></li>"

    chapters = "\n".join(
        f'        <tr><td class="ts">{c.get("ts", "")}</td><td>'
        f'<strong>{c.get("label") or c.get("title", "")}</strong>'
        f'{"<p>" + (c.get("detail") or c.get("summary", "")) + "</p>" if (c.get("detail") or c.get("summary")) else ""}</td></tr>'
        for c in ep.get("chapters", [])
    ) or '        <tr><td colspan="2">No chapters.</td></tr>'
    claims = "\n".join(f'        <li>{c}</li>' for c in ep.get("claims", [])) or "        <li>None recorded.</li>"
    names = "\n".join(f'        <li>{n}</li>' for n in ep.get("names", []))
    dur = f' · {ep["duration_min"]} min' if ep.get("duration_min") else ""
    src = f'<a href="{ep["video_url"]}">Listen to the episode ↗</a>' if ep.get("video_url") else ""
    headline = ep.get("headline") or f"{show_name} — {ep['date']}"

    quote = ep.get("quote") or {}
    quote_html = ""
    if isinstance(quote, dict) and quote.get("text"):
        quote_html = (
            f'      <blockquote class="pod-quote"><p>“{quote["text"]}”</p>'
            f'<cite>— {quote.get("ts", "")}</cite></blockquote>'
        )

    return EPISODE_TEMPLATE.format(
        head=site_parts.head(
            f"{headline} — {show_name} — bahansen.us",
            _short(ep.get("thesis", ""), 300),
            depth=1,
            og_type="article",
            canonical=f"/podcasts/{ep['slug']}",
            jsonld=seo.jsonld(f"/podcasts/{ep['slug']}", f"{headline} — {show_name}",
                              _short(ep.get("thesis", ""), 300),
                              published_iso=ep.get("date")),
        ),
        nav=site_parts.nav(depth=1, active="podcasts"),
        show_name=show_name,
        date_label=_label(ep.get("date", "")),
        duration=dur,
        headline=headline,
        source_link=src,
        summary=ep.get("summary", ""),
        quote=quote_html,
        need_to_know=need,
        thesis=ep.get("thesis", ""),
        key_points=key_points,
        chapters=chapters,
        claims=claims,
        names=names,
        why=ep.get("why", ""),
        footer=site_parts.footer(depth=1),
    )


def _show_link(show: dict, key: str) -> str:
    """RSS/YouTube links for a roster card. `youtube` holds a channel ID, not a
    URL, so it has to be turned into one — a bare ID as href is a dead link."""
    labels = {"rss": "RSS", "video_feed": "Video RSS", "youtube": "YouTube"}
    href = show[key]
    if key == "youtube" and not str(href).startswith("http"):
        href = f"https://www.youtube.com/channel/{href}"
    return f'<a href="{href}">{labels[key]}</a>'


def build(out: Path, content: Path, site_parts, seo) -> None:
    roster = load_roster(content)
    if not roster:
        return

    by_slug = {s["slug"]: s for s in roster}
    episodes = load_episodes(content)

    # episode pages first, so the landing page only ever links to pages that exist
    outdir = out / "podcasts"
    outdir.mkdir(parents=True, exist_ok=True)
    for ep in episodes:
        show = by_slug.get(ep.get("show", ""), {})
        page = _render_episode(ep, show.get("name", ep.get("show", "Podcast")), site_parts, seo)
        (outdir / ep["_filename"]).write_text(page)
        print(f"  podcast brief {ep['_filename']}")

    cards = "\n".join(
        EPISODE_CARD.format(
            date_label=_label(ep.get("date", "")),
            show_name=by_slug.get(ep.get("show", ""), {}).get("name", ep.get("show", "")),
            filename=ep["_filename"],
            headline=ep.get("headline", ""),
            thesis_short=_short(ep.get("thesis", "")),
        )
        for ep in episodes
    )
    episodes_block = EPISODES_SECTION.format(cards=cards) if episodes else (
        '    <p class="pod-note">No briefs published yet — the first ones land with this week\'s episodes.</p>'
    )

    shows = "\n".join(
        SHOW_CARD.format(
            cadence=s.get("cadence", ""),
            site=s.get("site", "#"),
            name=s.get("name", ""),
            why=s.get("why", ""),
            links=" · ".join(
                _show_link(s, k)
                for k in ("rss", "video_feed", "youtube")
                if s.get(k)
            ),
        )
        for s in roster
    )

    landing = LANDING.format(
        head=site_parts.head(
            "Podcasts — bahansen.us",
            "Episode briefs for the security and technology podcasts worth keeping up with: "
            "thesis, timestamped key points, chapters, claims and why it matters.",
            depth=0,
            canonical="/podcasts",
            jsonld=seo.jsonld("/podcasts", "Podcasts — bahansen.us",
                              "Episode briefs for the security and technology podcasts worth keeping up with."),
        ),
        nav=site_parts.nav(depth=0, active="podcasts"),
        episodes=episodes_block,
        shows=shows,
        footer=site_parts.footer(depth=0),
    )
    (out / "podcasts.html").write_text(landing)
    print(f"  podcasts.html ({len(episodes)} brief(s), {len(roster)} shows)")
