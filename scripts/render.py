#!/usr/bin/env python3
"""Unified renderer for the bahansen.us static site — the "theme engine".

Reads raw content files from content/ and renders complete pages into _site/:

  content/briefings/YYYY-MM-DD.html   -> _site/briefings/YYYY-MM-DD.html
                                        + _site/index.html (latest edition)
  content/articles/*.html             -> _site/articles/*.html  (scaffold)
  (generated)                         -> _site/history.html, _site/feed.xml

Two content formats are supported per briefing:
  - Google-Docs merged export (what n8n produces): full inline-styled HTML
    body; the renderer strips inline styles and relies on the theme CSS.
  - Normalized tier body (.brief-summary + .tier h2 + .tier-item): direct.

All rendered pages use depth-aware relative paths so the site works both at
the GitHub Pages project URL (/web/) and at a future custom-domain root.

Theme = assets/style.css (CSS variables) + site_parts.py (layout fragments).
Change the theme once; every page, past and future, follows it.
"""
import html as html_mod
import json
import re
import shutil
import sys
from datetime import datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
    LOCAL_TZ = ZoneInfo("America/New_York")
except Exception:  # pragma: no cover
    LOCAL_TZ = timezone.utc
from pathlib import Path

from urllib.parse import urlsplit

import site_parts
import seo

REPO = Path(__file__).resolve().parent.parent
CONTENT = REPO / "content"
SITE_BASE = "https://bahansen.us"  # public origin; never the github.io project URL
OUT = REPO / "_site"

# ---- templates ---------------------------------------------------------------

LANDING_TEMPLATE = """{head}
{nav}
  <main class="container">
    <section class="briefing-header">
      <h1>{title}</h1>
      <div class="threat-line {threat_class}">Overall Daily Threat Level: {threat_level}.</div>
      {publine}
    </section>

    <div class="briefing-body">
{body}
    </div>

    <p class="muted" style="margin-top:32px;"><a href="history.html">← View past briefings (History)</a></p>
  </main>
{footer}
</body>
</html>
"""

BRIEFING_TEMPLATE = """{head}
{nav}
  <main class="container">
    <section class="briefing-header">
      <a href="../history.html" class="back">← All briefings</a>
      <h1>{title}</h1>
      <div class="threat-line {threat_class}">Overall Daily Threat Level: {threat_level}.</div>
      {publine}
    </section>

    <div class="briefing-body">
{body}
    </div>
  </main>
{footer}
</body>
</html>
"""

HISTORY_TEMPLATE = """{head}
{nav}
  <main class="container">
    <section class="briefing-header">
      <h1>History — Past Briefings</h1>
      <p style="color:var(--text-dim);">Every edition of the Daily Security Intelligence Briefing, newest first. The latest edition is always the landing page.</p>
    </section>

{months}
  </main>
{footer}
</body>
</html>
"""

MONTH_TEMPLATE = """    <section class="history-month">
      <h2>{month_label}</h2>
{weeks}
    </section>
"""

WEEK_TEMPLATE = """      <h3 class="history-week">{week_label}</h3>
      <ul class="history-list">
{items}
      </ul>
"""

MONTH_FLAT_TEMPLATE = """    <section class="history-month">
      <h2>{month_label}</h2>
      <ul class="history-list">
{items}
      </ul>
    </section>
"""

HISTORY_ITEM = """        <li><span class="date">{date_label}{latest_tag}</span> — <a href="briefings/{filename}">{title}</a> <span class="threat {threat_class}">{threat_level}</span></li>"""

ARTICLES_INDEX_TEMPLATE = """{head}
{nav}
  <main class="container">
    <section class="briefing-header">
      <h1>Articles</h1>
      <p style="color:var(--text-dim);">Longer-form writing. Same theme, different format.</p>
    </section>

    <div class="briefings-list">
{cards}
    </div>
  </main>
{footer}
</body>
</html>
"""

ARTICLE_CARD = """      <div class="card">
        <div class="date">{date_label}</div>
        <h3><a href="articles/{filename}">{title}</a></h3>
      </div>
"""

ARTICLE_TEMPLATE = """{head}
{nav}
  <main class="container">
    <section class="briefing-header">
      <a href="../articles.html" class="back">← All articles</a>
      <h1>{title}</h1>
      <div class="meta muted">{date_label}</div>
    </section>

    <div class="briefing-body">
{body}
    </div>
  </main>
{footer}
</body>
</html>
"""

# ---- helpers -----------------------------------------------------------------

def threat_class(level: str) -> str:
    level = level.upper()
    if "CRITICAL" in level:
        return "threat-critical"
    if "HIGH" in level:
        return "threat-high"
    if "MODERATE" in level:
        return "threat-moderate"
    return "threat-low"


def extract_title_and_threat(raw: str, date_str: str) -> tuple:
    """Return (title, threat_level). Works for merged bodies, normalized bodies
    (with <!-- threat_level: X --> comment), and files missing both."""
    title = ""
    m = re.search(r"<h1[^>]*>(.*?)</h1>", raw, re.S)
    if m:
        title = re.sub(r"<[^>]+>", "", m.group(1)).strip()
    if not title:
        try:
            dt = datetime.strptime(date_str, "%Y-%m-%d")
            title = f"Daily Security Intelligence Briefing — {dt.strftime('%B %-d, %Y')}"
        except Exception:
            title = f"Daily Security Intelligence Briefing — {date_str}"
    threat = ""
    # 1) machine-readable comment (n8n contract)
    mt = re.search(r"<!--\s*threat_level:\s*([A-Za-z]+)\s*-->", raw)
    if not mt:
        # 2) inline text (merged Google-Docs bodies)
        mt = re.search(r"Overall Daily Threat Level:\s*([A-Z]+)", raw)
    if mt:
        threat = mt.group(1).upper()
    return title, threat


def _strip_style_attrs(html_text: str) -> str:
    """Remove every style=\"...\" attribute, tolerating nested double-quotes
    inside the value (Google Docs emits font-family:\"Poppins\" etc.). Google
    Docs always places style LAST in the tag and closes the value with `">`,
    so the closing quote is the last quote before the tag's '>'."""
    out = []
    i = 0
    n = len(html_text)
    while i < n:
        if html_text[i] == "<":
            j = html_text.find(">", i)
            if j == -1:
                out.append(html_text[i:])
                break
            tag = html_text[i:j+1]
            new_tag = []
            k = 0
            tl = len(tag)
            while k < tl:
                m = re.match(r'\s+style\s*=\s*"', tag[k:])
                if m:
                    start = k + m.end()  # after the opening quote
                    # closing quote = last '"' before the tag's '>'
                    close = tag.rfind('"', start, tl - 1)
                    if close > start:
                        k = close + 1   # consume the whole attribute
                        continue
                    k = start
                    continue
                new_tag.append(tag[k])
                k += 1
            out.append("".join(new_tag))
            i = j + 1
        else:
            out.append(html_text[i])
            i += 1
    return "".join(out)


def clean_merged_body(raw: str) -> str:
    """Strip the Google-Docs inline styles + duplicated headers from a merged body."""
    body = raw
    # remove the outer title h1 (renderer supplies it) + Executive Threat Brief h1
    body = re.sub(r"<h1[^>]*>Daily Security Intelligence Briefing.*?</h1>", "", body, flags=re.S)
    body = re.sub(r"<h1[^>]*>Executive Threat Brief.*?</h1>", "", body, flags=re.S)
    # any remaining h1 (legacy merged bodies carried one per article) becomes h2:
    # the renderer supplies the page's only h1, and 2026-08-28 shipped 19 of them.
    body = re.sub(r"<h1(\s[^>]*)?>", r"<h2\1>", body).replace("</h1>", "</h2>")
    # remove the threat-level paragraph (renderer supplies it)
    body = re.sub(r"<p[^>]*>Overall Daily Threat Level:.*?</p>", "", body, flags=re.S)
    # strip inline styles (nested-quote safe, tag-aware)
    body = _strip_style_attrs(body)
    body = re.sub(r'<spanRoboto Mono["\']*>', "<span>", body)
    body = re.sub(r"<p>\s*</p>", "", body)
    return body.strip()


def normalize_tier_body(raw: str) -> str:
    """Normalized body already has .brief-summary/.tier/.tier-item — pass through
    (theme CSS styles them)."""
    return raw.strip()


def parse_date(date_str: str) -> datetime | None:
    try:
        return datetime.strptime(date_str, "%Y-%m-%d")
    except Exception:
        return None


def _excerpt(text: str, limit: int = 155) -> str:
    """SERP-sized description cut on a word boundary, never mid-word.

    Returns PLAIN text: callers that place it in an attribute (site_parts.head)
    or in XML (build_feed) escape it themselves. The old behaviour sliced at a
    fixed 150 characters, which published fragments like '...threatening enter'.
    """
    t = html_mod.unescape(" ".join((text or "").split())).replace('"', "")
    if len(t) <= limit:
        return t
    cut = t[:limit].rsplit(" ", 1)[0].rstrip(" ,;:—-")
    return cut + "…"


def parse_published(data) -> datetime | None:
    """The real publish moment, in America/New_York, when the artifact records one."""
    raw = data.get("published_at") if isinstance(data, dict) else None
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except Exception:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    try:
        return dt.astimezone(LOCAL_TZ)
    except Exception:
        return dt


def format_published(dt) -> str:
    return dt.strftime("%A, %B %-d, %Y · %-I:%M %p %Z")


# ---- history -----------------------------------------------------------------

def build_history(entries: list) -> str:
    """entries: list of dicts {date, filename, title, threat}. Group by month;
    current month gets week sub-groups, older months flat lists."""
    entries.sort(key=lambda e: e["date"], reverse=True)
    now = datetime.now()
    current_ym = now.strftime("%Y-%m")

    months: dict[str, list] = {}
    for e in entries:
        ym = e["date"][:7]
        months.setdefault(ym, []).append(e)

    sections = []
    for ym in sorted(months.keys(), reverse=True):
        dt = datetime.strptime(ym, "%Y-%m")
        month_label = dt.strftime("%B %Y")
        items = months[ym]
        if ym == current_ym:
            # group by week (Mon-based), newest week first
            weeks: dict[datetime, list] = {}
            for e in items:
                d = parse_date(e["date"])
                if d is None:
                    continue
                monday = d - timedelta(days=d.weekday())
                weeks.setdefault(monday, []).append(e)
            week_blocks = []
            for monday in sorted(weeks.keys(), reverse=True):
                sunday = monday + timedelta(days=6)
                week_label = f"Week of {monday.strftime('%b %-d')}"
                if sunday.month != monday.month:
                    week_label += f" – {sunday.strftime('%b %-d')}"
                rows = [render_history_item(e, is_latest=(e is items[0] and ym == current_ym and monday == max(weeks.keys()))) for e in sorted(weeks[monday], key=lambda x: x["date"], reverse=True)]
                week_blocks.append(WEEK_TEMPLATE.format(week_label=week_label, items="\n".join(rows)))
            sections.append(MONTH_TEMPLATE.format(month_label=month_label, weeks="\n".join(week_blocks)))
        else:
            rows = [render_history_item(e, is_latest=False) for e in items]
            sections.append(MONTH_FLAT_TEMPLATE.format(month_label=month_label, items="\n".join(rows)))
    return "\n".join(sections)


def render_history_item(e: dict, is_latest: bool) -> str:
    latest_tag = " · LATEST" if is_latest else ""
    try:
        date_label = datetime.strptime(e["date"], "%Y-%m-%d").strftime("%b %-d, %Y")
    except Exception:
        date_label = e["date"]
    if e.get("published"):
        date_label += " · " + e["published"].strftime("%-I:%M %p %Z")
    tc = threat_class(e.get("threat", ""))
    return HISTORY_ITEM.format(
        date_label=date_label,
        latest_tag=latest_tag,
        filename=e["filename"],
        title=e["title"],
        threat_class=tc,
        threat_level=e.get("threat", ""),
    )


# ---- feed --------------------------------------------------------------------

def build_feed(entries: list) -> str:
    entries.sort(key=lambda e: e["date"], reverse=True)
    items = []
    for e in entries:
        dt = parse_date(e["date"])
        if e.get("published"):
            pub = e["published"].strftime("%a, %d %b %Y %H:%M:%S %z")
        else:
            pub = dt.strftime("%a, %d %b %Y 00:00:00 +0000") if dt else ""
        # Canonical (extensionless) URL: Cloudflare Pages 308s the .html form,
        # so a feed that hands out .html links sends every reader through a hop.
        link = f"{SITE_BASE}/briefings/{e['date']}"
        items.append(f"""    <item>
      <title>{html_mod.escape(e['title'])}</title>
      <link>{link}</link>
      <guid>{link}</guid>
      <pubDate>{pub}</pubDate>
      <description>{html_mod.escape(e.get('excerpt', ''))}</description>
    </item>""")
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">
  <channel>
    <title>bahansen.us — Daily Security Intelligence Briefing</title>
    <link>{SITE_BASE}/</link>
    <description>The Daily Security Intelligence Briefing from bahansen.us — tiered security intelligence for busy operators.</description>
    <atom:link href="{SITE_BASE}/feed.xml" rel="self" type="application/rss+xml"/>
{chr(10).join(items)}
  </channel>
</rss>
"""


# ---- main --------------------------------------------------------------------

def render_briefing(date_str: str, raw: str, entries_meta: list) -> None:
    title, threat = extract_title_and_threat(raw, date_str)
    if "<span" in raw and "tier-item" not in raw:
        body = clean_merged_body(raw)
        # merged body: wrap in .merged for the scoped theme styles
        body = f'<div class="merged">\n{body}\n    </div>'
        summary = extract_summary(raw)
    else:
        body = normalize_tier_body(raw)
        summary = ""
    # normalize_tier_body() leaves summary empty and legacy bodies phrase the
    # summary differently, so ask both extractors before falling back to the
    # title (which made the description identical to the headline).
    excerpt = _excerpt(summary or extract_description(raw) or title)

    # briefing page (depth 1)
    page = BRIEFING_TEMPLATE.format(
        head=site_parts.head(
            title, excerpt, depth=1,
            canonical=f"/briefings/{date_str}",
            og_type="article",
            jsonld=seo.jsonld(f"/briefings/{date_str}", title, excerpt,
                              published_iso=date_str),
        ),
        nav=site_parts.nav(depth=1, active="history"),
        title=title,
        threat_class=threat_class(threat),
        threat_level=threat or "—",
        publine="",
        body=body,
        footer=site_parts.footer(depth=1),
    )
    out_dir = OUT / "briefings"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{date_str}.html").write_text(page)

    # landing page (depth 0) if latest
    if date_str == entries_meta[0]["date"]:
        landing = LANDING_TEMPLATE.format(
            head=site_parts.head(
                title, excerpt, depth=0, canonical="/", og_type="article",
                jsonld=seo.jsonld("/", title, excerpt, published_iso=date_str),
            ),
            nav=site_parts.nav(depth=0),
            title=title,
            threat_class=threat_class(threat),
            threat_level=threat or "—",
            publine="",
            body=body,
            footer=site_parts.footer(depth=0),
        )
        (OUT / "index.html").write_text(landing)


# ---- canonical JSON renderer -------------------------------------------------
# Renders content/briefings/YYYY-MM-DD.json — pure data, no HTML/formatting.
# Produces the same .brief-summary / .h2.tier / .tier-item structure the theme
# already styles, so JSON briefings look identical to normalized HTML ones.

def _item_link(text: str, url: str) -> str:
    """Render text as an external link when a valid source URL is present."""
    u = (url or "").strip()
    if not u.lower().startswith(("http://", "https://")):
        return html_mod.escape(text)
    return (
        f'<a href="{html_mod.escape(u, quote=True)}" target="_blank" '
        f'rel="noopener noreferrer">{html_mod.escape(text)}</a>'
    )


def render_json_briefing(date_str: str, data: dict, entries_meta: list) -> None:
    title = data.get("title") or f"Daily Security Intelligence Briefing — {date_str}"
    threat = (data.get("threat_level") or "").upper()
    summary = data.get("summary", "")
    pub = parse_published(data)
    publine = (f'<div class="muted" style="margin-top:8px;">Published {format_published(pub)}</div>'
               if pub else "")

    parts = []
    if summary:
        parts.append(f'<div class="brief-summary">{html_mod.escape(summary)}</div>')

    tiers = [
        ("tier1", "Tier 1 — Priority Targets (Must-Read)"),
        ("tier2", "Tier 2 — Essential Intelligence (Summaries &amp; Analysis)"),
        ("tier3", "Tier 3 — Industry Noise &amp; Awareness Only"),
    ]
    for key, header in tiers:
        items = data.get(key) or []
        if not items:
            continue
        if key == "tier3":
            parts.append(f'<h2 class="tier">{header}</h2>')
            parts.append('<div class="tier-item">')
            for it in items:
                text = it.get("text", "") if isinstance(it, dict) else str(it)
                url = it.get("url", "") if isinstance(it, dict) else ""
                if text:
                    parts.append(f"<p>• {_item_link(text, url)}</p>")
            parts.append("</div>")
        else:
            parts.append(f'<h2 class="tier">{header}</h2>')
            for it in items:
                parts.append('<div class="tier-item">')
                parts.append(f'<h3>{_item_link(it.get("title", ""), it.get("url", ""))}</h3>')
                for field in it.get("fields", []):
                    label = field.get("label", "")
                    value = field.get("value", "")
                    if value:
                        parts.append(
                            f'<p><span class="label">{html_mod.escape(label)}:</span> {html_mod.escape(value)}</p>'
                        )
                parts.append("</div>")

    body = "\n".join(parts)
    excerpt = _excerpt(summary or title)

    page = BRIEFING_TEMPLATE.format(
        head=site_parts.head(
            title, excerpt, depth=1,
            canonical=f"/briefings/{date_str}",
            og_type="article",
            jsonld=seo.jsonld(f"/briefings/{date_str}", title, excerpt,
                              published_iso=pub.isoformat() if pub else date_str),
        ),
        nav=site_parts.nav(depth=1, active="history"),
        title=title,
        threat_class=threat_class(threat),
        threat_level=threat or "—",
        publine=publine,
        body=body,
        footer=site_parts.footer(depth=1),
    )
    out_dir = OUT / "briefings"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{date_str}.html").write_text(page)

    if date_str == entries_meta[0]["date"]:
        landing = LANDING_TEMPLATE.format(
            head=site_parts.head(
                title, excerpt, depth=0, canonical="/", og_type="article",
                jsonld=seo.jsonld("/", title, excerpt,
                                  published_iso=pub.isoformat() if pub else date_str),
            ),
            nav=site_parts.nav(depth=0),
            title=title,
            threat_class=threat_class(threat),
            threat_level=threat or "—",
            publine=publine,
            body=body,
            footer=site_parts.footer(depth=0),
        )
        (OUT / "index.html").write_text(landing)


def extract_summary(raw: str) -> str:
    m = re.search(r"Overall Daily Threat Level:\s*[A-Z]+\.", raw)
    if not m:
        return ""
    s = raw[m.end():]
    s = re.sub(r"<[^>]+>", "", s)
    s = s.replace("&nbsp;", " ")
    m2 = re.search(r"TIER 1:", s)
    if m2:
        s = s[:m2.start()]
    return re.sub(r"\s+", " ", s).strip()


def extract_description(raw: str) -> str:
    """Summary text for a legacy briefing body.

    The July–August editions put their summary in `<div class="brief-summary">`
    prefixed with 'Executive Threat Brief:'; extract_summary() only understands
    the later 'Overall Daily Threat Level: X.' phrasing, so it returned "" for
    13 of the 15 legacy files and their meta description fell back to the title.
    """
    m = re.search(r'<div class="brief-summary">(.*?)</div>', raw, re.S)
    if m:
        s = re.sub(r"<[^>]+>", "", m.group(1))
        s = re.sub(r"^\s*Executive Threat Brief:\s*", "", s.strip())
        s = html_mod.unescape(s)
        return re.sub(r"\s+", " ", s).strip()
    return extract_summary(raw)


def copy_static() -> None:
    for name in ("style.css", "logo.jpg", "favicon-192.png",
                 "apple-touch-icon.png", "og-card.png"):
        shutil.copy(REPO / "assets" / name, OUT / "assets" / name)
    shutil.copy(REPO / "BAHansen_Logo.jpeg", OUT / "BAHansen_Logo.jpeg")
    # self-contained tools (no build step, no server): tools/* -> _site/tools/*
    if (REPO / "tools").is_dir():
        shutil.copytree(REPO / "tools", OUT / "tools", dirs_exist_ok=True)


def build_about() -> None:
    page = """{head}
{nav}
  <main class="container">
    <section class="briefing-header">
      <h1>About</h1>
      <p style="color:var(--text-dim);">Who's behind bahansen.us and how the Daily Security Intelligence Briefing is made.</p>
    </section>

    <div class="briefing-body">
      <div class="brief">bahansen.us is the personal site of B.A. Hansen — a daily security intelligence briefing, home lab notes, and security research.</div>

      <h2>The Daily Security Intelligence Briefing</h2>
      <p>Every morning a fresh security briefing is published, cut through the noise to the signal that matters for operators. It is organized into three tiers:</p>
      <ul class="tag-list">
        <li><span class="tag-label">Tier 1</span> Priority targets — must-read items with sector/world-scale impact (mass-exploited zero-days, cloud-identity breaks, nation-state critical infrastructure).</li>
        <li><span class="tag-label">Tier 2</span> Essential intelligence — the default home for vulnerability news, patch notes, write-ups, and analysis.</li>
        <li><span class="tag-label">Tier 3</span> Industry noise — funding news, market speculation, and aging follow-ups worth a skim.</li>
      </ul>
      <p>Each edition carries an <em>Overall Daily Threat Level</em> (Critical / High / Moderate / Low) and a one-to-two sentence threat-vector summary at the top.</p>

      <h2>How it's made</h2>
      <p>The briefing is generated by an automated pipeline: a research pass pulls the day's security news, deduplicates it against prior coverage, and classifies each item into the tier structure above. It's assembled and published every morning.</p>

      <h2>This site</h2>
      <p>A static site, served through Cloudflare — quick to load, no accounts, no tracking cookies, no advertising, and nothing to sign up for. The full archive lives under <a href="history.html">History</a>.</p>
    </div>
  </main>
{footer}
</body>
</html>
""".format(
        head=site_parts.head(
            "About — bahansen.us",
            "Who runs bahansen.us and how the Daily Security Intelligence Briefing is produced.",
            depth=0, canonical="/about",
            jsonld=seo.jsonld("/about", "About bahansen.us",
                              "Who runs bahansen.us and how the Daily Security Intelligence Briefing is produced."),
        ),
        nav=site_parts.nav(depth=0, active="about"),
        footer=site_parts.footer(depth=0),
    )
    (OUT / "about.html").write_text(page)
    print("  about.html")


def build_privacy() -> None:
    page = """{head}
{nav}
  <main class="container">
    <section class="briefing-header">
      <h1>Privacy Policy</h1>
      <p style="color:var(--text-dim);"><em>Effective date: November 28, 2026</em></p>
    </section>

    <div class="briefing-body">
      <div class="brief">This site is a personal website operated by B.A. Hansen. This page describes what information is collected and how it is used.</div>

      <h2>Information I collect</h2>
      <p>No accounts, no forms, no advertising, and nothing sold or shared — ever. There's no mailing list and no newsletter, so I never ask for your email address. The only thing I count is page views, so I can tell whether anyone is actually reading these briefings. That count is anonymous and cookie-free: it tells me a page was opened, not who opened it.</p>

      <h2>Cookies</h2>
      <p>The pages themselves don't set cookies. Cloudflare, which sits in front of the site, may set one short-lived cookie to tell a real visitor from a bot — that's security, not tracking.</p>

      <h2>Hosting &amp; third-party services</h2>
      <p>Pages are served through Cloudflare, which handles every connection. Cloudflare processes ordinary request information — IP address, browser type, the page requested — both to deliver pages and to keep bad traffic away, under its own privacy policy, and holds it only as long as it's useful. The site's source and build live on GitHub; GitHub still compiles the site but no longer serves the public pages, and it doesn't see who visits.</p>

      <h2>Contact</h2>
      <p>There's no contact form here, and nothing you type is collected. Questions about this policy can go through whatever channel you already have for me.</p>
    </div>
  </main>
{footer}
</body>
</html>
""".format(
        head=site_parts.head(
            "Privacy Policy — bahansen.us",
            "Privacy policy for bahansen.us, the personal website of B.A. Hansen.",
            depth=0, canonical="/privacy",
            jsonld=seo.jsonld("/privacy", "Privacy Policy — bahansen.us",
                              "Privacy policy for bahansen.us, the personal website of B.A. Hansen."),
        ),
        nav=site_parts.nav(depth=0, active="privacy"),
        footer=site_parts.footer(depth=0),
    )
    (OUT / "privacy.html").write_text(page)
    print("  privacy.html")


# ---- outbound links ---------------------------------------------------------

# Hosts that are the site itself: their links stay in the same tab. Anything
# else (news sources, feeds, YouTube deep links, the shows' own sites) opens in
# a new tab so a reader never loses the brief they were reading.
INTERNAL_HOSTS = {"bahansen.us", "bahansenus.github.io", "bahansen-us.pages.dev"}

_A_TAG = re.compile(r"<a\b([^>]*)>", re.I)
_HREF_ATTR = re.compile(r'href\s*=\s*"([^"]*)"', re.I)
_REL_ATTR = re.compile(r'rel\s*=\s*"([^"]*)"', re.I)
_TARGET_ATTR = re.compile(r"\btarget\s*=", re.I)


def _is_external(href: str) -> bool:
    """True for an absolute http(s) link that points off-site."""
    if not href.lower().startswith(("http://", "https://")):
        return False
    host = urlsplit(href).netloc.lower().split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    return host not in INTERNAL_HOSTS


def externalize_links(out: Path) -> int:
    """Add target="_blank" rel="noopener noreferrer" to every outbound <a>.

    Done as one pass over the built HTML rather than per-template, so historic
    briefings and the copied tools/ page get it too — and a new section cannot
    forget. rel is merged, not replaced, and an existing target is left alone.
    """
    count = 0

    def rewrite(match: re.Match) -> str:
        nonlocal count
        attrs = match.group(1)
        href_match = _HREF_ATTR.search(attrs)
        if not href_match or not _is_external(href_match.group(1)):
            return match.group(0)
        if _TARGET_ATTR.search(attrs):
            return match.group(0)
        rel_match = _REL_ATTR.search(attrs)
        if rel_match:
            rels = set(rel_match.group(1).split()) | {"noopener", "noreferrer"}
            attrs = attrs[: rel_match.start()] + f'rel="{" ".join(sorted(rels))}"' + attrs[rel_match.end():]
        else:
            attrs = attrs + ' rel="noopener noreferrer"'
        count += 1
        return f'<a{attrs} target="_blank">'

    for page in out.rglob("*.html"):
        text = page.read_text(encoding="utf-8")
        new = _A_TAG.sub(rewrite, text)
        if new != text:
            page.write_text(new, encoding="utf-8")
    return count


def main():
    # fresh output
    if OUT.exists():
        shutil.rmtree(OUT)
    (OUT / "assets").mkdir(parents=True, exist_ok=True)
    copy_static()

    # gather briefing entries (both legacy .html and canonical .json; .json wins)
    entries = []
    seen_dates: set[str] = set()
    for f in sorted((CONTENT / "briefings").glob("*.json")):
        date_m = re.search(r"(\d{4}-\d{2}-\d{2})", f.name)
        if not date_m:
            continue
        date_str = date_m.group(1)
        try:
            data = json.loads(f.read_text())
        except Exception:
            print(f"  SKIP (bad JSON): {f.name}", file=sys.stderr)
            continue
        title = data.get("title") or f"Daily Security Intelligence Briefing — {date_str}"
        threat = (data.get("threat_level") or "").upper()
        # links/history/feed always point at the rendered .html page
        entries.append({"date": date_str, "filename": f"{date_str}.html", "title": title, "threat": threat, "kind": "json", "data": data, "published": parse_published(data)})
        seen_dates.add(date_str)
    for f in sorted((CONTENT / "briefings").glob("*.html")):
        date_m = re.search(r"(\d{4}-\d{2}-\d{2})", f.name)
        if not date_m:
            continue
        date_str = date_m.group(1)
        if date_str in seen_dates:
            print(f"  SKIP (json supersedes): {f.name}")
            continue
        raw = f.read_text()
        title, threat = extract_title_and_threat(raw, date_str)
        entries.append({"date": date_str, "filename": f"{date_str}.html", "title": title, "threat": threat, "kind": "html", "raw": raw, "published": None})
    entries.sort(key=lambda e: e["date"], reverse=True)

    for e in entries:
        if e["kind"] == "json":
            render_json_briefing(e["date"], e["data"], entries)
        else:
            render_briefing(e["date"], e["raw"], entries)
        print(f"  briefing {e['date']} ({e['kind']}): {e['title'][:50]}")

    # history
    history_html = HISTORY_TEMPLATE.format(
        head=site_parts.head(
            "History — Past Briefings — bahansen.us",
            "Every past edition of the Daily Security Intelligence Briefing, newest first.",
            depth=0, canonical="/history",
            jsonld=seo.jsonld("/history", "History — Past Briefings",
                              "Every past edition of the Daily Security Intelligence Briefing, newest first."),
        ),
        nav=site_parts.nav(depth=0, active="history"),
        months=build_history(entries),
        footer=site_parts.footer(depth=0),
    )
    (OUT / "history.html").write_text(history_html)
    print("  history.html")

    # feed
    # build_feed() reads e['excerpt'], which nothing populated — every <item>
    # shipped an empty <description>. Fill it from the artifact's summary.
    for e in entries:
        if e.get("excerpt"):
            continue
        if e.get("kind") == "json":
            e["excerpt"] = _excerpt(e["data"].get("summary") or e["title"])
        else:
            e["excerpt"] = _excerpt(extract_summary(e.get("raw", "")) or e["title"])
    (OUT / "feed.xml").write_text(build_feed(entries))
    print("  feed.xml")

    # articles scaffold
    articles = sorted((CONTENT / "articles").glob("*.html"))
    cards = []
    for a in articles:
        raw = a.read_text()
        m = re.search(r"<h1[^>]*>(.*?)</h1>", raw, re.S)
        title = re.sub(r"<[^>]+>", "", m.group(1)).strip() if m else a.stem
        md = re.search(r"(\d{4}-\d{2}-\d{2})", a.name)
        date_label = md.group(1) if md else ""
        cards.append(ARTICLE_CARD.format(date_label=date_label, filename=a.name, title=title))
        # article page
        page = ARTICLE_TEMPLATE.format(
            head=site_parts.head(
                title, title, depth=1, og_type="article",
                canonical=f"/articles/{a.stem}",
                jsonld=seo.jsonld(f"/articles/{a.stem}", title, title,
                                  published_iso=date_label or None),
            ),
            nav=site_parts.nav(depth=1, active="articles"),
            title=title,
            date_label=date_label,
            body=raw,
            footer=site_parts.footer(depth=1),
        )
        (OUT / "articles").mkdir(parents=True, exist_ok=True)
        (OUT / "articles" / a.name).write_text(page)
        print(f"  article {a.name}")
    articles_index = ARTICLES_INDEX_TEMPLATE.format(
        head=site_parts.head(
            "Articles — bahansen.us",
            "Security and AI-governance writing published on bahansen.us.",
            depth=0, canonical="/articles",
            jsonld=seo.jsonld("/articles", "Articles — bahansen.us",
                              "Security and AI-governance writing published on bahansen.us."),
        ),
        nav=site_parts.nav(depth=0, active="articles"),
        cards="\n".join(cards) if cards else "      <p class=\"muted\">No articles yet — coming soon.</p>",
        footer=site_parts.footer(depth=0),
    )
    (OUT / "articles.html").write_text(articles_index)
    print("  articles.html")

    # Podcasts are intentionally NOT published on production until the section
    # is finished on the staging site (staging.bahansen.us). content/podcasts
    # and scripts/podcasts_pages.py are kept in the repo for that work.
    # podcasts_pages.build(OUT, CONTENT, site_parts, seo)

    # about + privacy
    build_about()
    build_privacy()

    # search-engine artifacts: robots.txt, sitemap.xml, 404.html, IndexNow key
    seo.write_all(OUT)

    # every outbound link opens in a new tab (applies to all pages, incl. the
    # copied tools/ page and every historic briefing)
    n_links = externalize_links(OUT)
    print(f"  external links opened in new tab: {n_links}")

    print("DONE")


if __name__ == "__main__":
    main()
