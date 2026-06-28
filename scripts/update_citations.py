#!/usr/bin/env python3
"""
update_citations.py
--------------------
Monthly maintenance script for index.html. Two jobs:

  JOB 1 — CITATIONS (unchanged from the original version)
    Updates the total citation count (every "182+" mention), the per-year
    citation bar chart, and the "Last updated" label, by reading/writing the
    <script id="citation-data"> metadata block.

  JOB 2 — NEW PUBLICATIONS (new)
    Detects books and peer-reviewed articles on Google Scholar that aren't
    on the page yet, classifies each as a book or an article, inserts a new
    entry into the correct section, and bumps the relevant counter
    ("26+ Published Books" / "15+ Peer-Reviewed Articles") everywhere it's
    mentioned in the page. Tracking is done via the
    <script id="publication-data"> metadata block so re-running this never
    inserts the same publication twice.

Both jobs fail safe: if Scholar is unreachable, blocks the request, or
changes its markup so something can't be parsed, that JOB is skipped (logged
as a warning) without touching index.html — the other job still runs
normally.

Usage:
    python scripts/update_citations.py path/to/index.html

Environment variables:
    SCHOLAR_USER_ID   Google Scholar "user=" ID (defaults to the ID already
                       linked in index.html).
"""

import difflib
import json
import os
import re
import sys
from datetime import date

import requests
from bs4 import BeautifulSoup

SCHOLAR_USER_ID = os.environ.get("SCHOLAR_USER_ID", "oIXHiOsAAAAJ")
SCHOLAR_PROFILE_URL = f"https://scholar.google.com/citations?user={SCHOLAR_USER_ID}&hl=en"
# Scholar paginates; &cstart/&pagesize fetch the full list in one page (cap at
# 200 — this author has nowhere near that many entries, but it's a safe cap).
SCHOLAR_PUBLIST_URL = (
    f"https://scholar.google.com/citations?user={SCHOLAR_USER_ID}&hl=en"
    f"&cstart=0&pagesize=200&sortby=pubdate"
)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )
}

MAX_YEARS_TO_PLOT = 10
CHART_TOP = 20
CHART_BOTTOM = 160
CHART_HEIGHT = CHART_BOTTOM - CHART_TOP
BAR_WIDTH = 40
BAR_STEP = 54
START_X = 40

# Each newly-detected Scholar entry that classifies as a "book" bumps the
# book counter by this much, on the assumption (per this author's existing
# pattern on the page) that every book is published in both English and
# Vietnamese. If Scholar ever starts indexing both language editions as two
# *separate* entries, change this to 1 so you don't double-count.
BOOK_COUNT_INCREMENT = 2
ARTICLE_COUNT_INCREMENT = 1

# Heuristics for classifying a Scholar entry as a book vs. a peer-reviewed
# article, based on its venue string (the "journal/publisher, year" line).
BOOK_VENUE_SIGNALS = [
    "press", "publishing", "publisher", "books", "silicon valley professor",
]
ARTICLE_VENUE_SIGNALS = [
    "journal", "proceedings", "conference", "transactions", "review",
    "international journal", "computer and communications",
]

FUZZY_MATCH_THRESHOLD = 0.85  # for bootstrapping against existing page text


def log(msg):
    print(f"[update_citations] {msg}", file=sys.stderr)


# ============================================================================
# JOB 1 — CITATIONS  (same as before)
# ============================================================================

def fetch_html(url):
    resp = requests.get(url, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    return resp.text


def parse_total_citations(soup):
    table = soup.find("table", id="gsc_rsb_st")
    if not table:
        return None
    rows = table.find_all("tr")
    if not rows:
        return None
    cells = rows[0].find_all("td", class_="gsc_rsb_std")
    if not cells:
        return None
    try:
        return int(cells[0].get_text(strip=True).replace(",", ""))
    except ValueError:
        return None


def parse_per_year_citations(soup):
    graph = soup.find(id="gsc_g")
    if not graph:
        return {}
    years = [el.get_text(strip=True) for el in graph.select(".gsc_g_t")]
    counts = [el.get_text(strip=True) for el in graph.select(".gsc_g_al")]
    if not years or len(years) != len(counts):
        return {}
    out = {}
    for y, c in zip(years, counts):
        try:
            out[int(y)] = int(c.replace(",", ""))
        except ValueError:
            continue
    return out


def read_json_block(html, block_id):
    m = re.search(
        r'<script type="application/json" id="' + re.escape(block_id) + r'">\s*(\{.*?\})\s*</script>',
        html, re.S,
    )
    if not m:
        raise RuntimeError(f"{block_id} metadata block not found in index.html")
    return json.loads(m.group(1)), m.span(1)


def write_json_block(html, block_id, new_obj):
    new_json = json.dumps(new_obj)
    html, n = re.subn(
        r'(<script type="application/json" id="' + re.escape(block_id) + r'">\s*)\{.*?\}(\s*</script>)',
        lambda m: m.group(1) + new_json + m.group(2),
        html, flags=re.S,
    )
    return html, n > 0


def build_bars_svg(years_dict):
    years_sorted = sorted(years_dict.keys())[-MAX_YEARS_TO_PLOT:]
    values = [years_dict[y] for y in years_sorted]
    max_val = max(values, default=1) or 1
    running = 0
    cumulative = []
    for v in values:
        running += v
        cumulative.append(running)
    max_cum = max(cumulative, default=1) or 1

    bar_groups, poly_points = [], []
    for i, (year, val) in enumerate(zip(years_sorted, values)):
        x = START_X + i * BAR_STEP
        cx = x + BAR_WIDTH / 2
        height = round(val * CHART_HEIGHT / max_val, 1)
        y = round(CHART_BOTTOM - height, 1)
        label_y = max(y - 4, 12)
        bar_groups.append(
            f'<g class="ctl-bar-group"><rect class="ctl-bar" x="{x}" y="{y}" '
            f'width="{BAR_WIDTH}" height="{height}"/>'
            f'<text class="ctl-count-label" x="{cx}" y="{label_y}">{val}</text>'
            f'<text class="ctl-year-label" x="{cx}" y="176">{year}</text></g>'
        )
        cum_y = round(CHART_BOTTOM - (cumulative[i] * CHART_HEIGHT / max_cum), 1)
        poly_points.append(f"{cx},{cum_y}")

    bars_xml = "\n".join(bar_groups)
    polyline = f'<polyline class="ctl-bar-cum" points="{" ".join(poly_points)}"/>'
    return f"{bars_xml}\n{polyline}"


def run_citations_job(html, today):
    changed = False
    try:
        old_meta, _ = read_json_block(html, "citation-data")
    except RuntimeError as e:
        log(f"ERROR (citations job): {e}")
        return html, False
    old_total = old_meta.get("total")

    try:
        scholar_html = fetch_html(SCHOLAR_PROFILE_URL)
    except requests.RequestException as e:
        log(f"WARNING (citations job): could not reach Google Scholar ({e}); skipping")
        return html, False

    soup = BeautifulSoup(scholar_html, "html.parser")
    new_total = parse_total_citations(soup)
    years_dict = parse_per_year_citations(soup)

    if new_total is None:
        log("WARNING (citations job): could not parse citation total; skipping")
        return html, False

    if new_total < (old_total or 0):
        log(f"WARNING (citations job): scraped total ({new_total}) is lower than "
            f"stored total ({old_total}); looks like a bad scrape — skipping")
        return html, False

    if new_total != old_total:
        pattern = re.compile(r"(?<!\d)" + re.escape(str(old_total)) + r"\+")
        html, n = pattern.subn(f"{new_total}+", html)
        log(f"Replaced {n} citation-total mentions ({old_total}+ -> {new_total}+)")
        changed = changed or n > 0

    if years_dict:
        new_bars = build_bars_svg(years_dict)
        new_html, n = re.subn(
            r"(<!-- CITATION_BARS_START -->\n).*?(\n<!-- CITATION_BARS_END -->)",
            lambda m: m.group(1) + new_bars + m.group(2),
            html, flags=re.S,
        )
        if n:
            html = new_html
            changed = True
            log("Regenerated per-year citation bar chart")
        else:
            log("WARNING (citations job): CITATION_BARS markers not found; chart left unchanged")
    else:
        years_dict = {int(k): v for k, v in old_meta.get("years", {}).items()}

    label = f"Source: Google Scholar profile &middot; Last updated {today.strftime('%B %Y')}"
    new_html, n = re.subn(
        r'(<span class="cite-timeline-header-sub" id="cite-last-updated">).*?(</span>)',
        lambda m: m.group(1) + label + m.group(2),
        html,
    )
    if n:
        html = new_html
        changed = True

    new_meta = {
        "total": new_total if new_total else old_total,
        "updated": today.isoformat(),
        "years": {str(y): v for y, v in sorted(years_dict.items())},
    }
    html, n = write_json_block(html, "citation-data", new_meta)
    changed = changed or n

    return html, changed


# ============================================================================
# JOB 2 — NEW PUBLICATIONS
# ============================================================================

def parse_publication_list(soup):
    """
    Scrapes the author's publication table (#gsc_a_b). Returns a list of
    dicts: {key, title, venue, year, link}.
    'key' is the Scholar cluster ID when available (most reliable), else a
    normalized-title fallback.
    """
    table = soup.find("table", id="gsc_a_b")
    if not table:
        return []
    out = []
    for row in table.find_all("tr", class_="gsc_a_tr"):
        title_el = row.find("a", class_="gsc_a_at")
        if not title_el:
            continue
        title = title_el.get_text(strip=True)
        href = title_el.get("href", "")
        m = re.search(r"citation_for_view=[^:]+:([\w-]+)", href)
        key = f"cluster:{m.group(1)}" if m else f"title:{normalize_title(title)}"

        gray_divs = title_el.find_parent("td").find_all("div", class_="gs_gray")
        venue = gray_divs[1].get_text(strip=True) if len(gray_divs) > 1 else ""
        year_el = row.find("span", class_="gsc_a_h")
        year = None
        if year_el:
            ytext = year_el.get_text(strip=True)
            if ytext.isdigit():
                year = int(ytext)
        if year is None:
            ym = re.search(r"\b(19|20)\d{2}\b", venue)
            if ym:
                year = int(ym.group(0))

        out.append({
            "key": key,
            "title": title,
            "venue": venue,
            "year": year,
            "link": "https://scholar.google.com" + href if href.startswith("/") else href,
        })
    return out


def normalize_title(title):
    t = title.lower().strip()
    t = re.sub(r"[^a-z0-9]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def classify_publication(title, venue):
    v = venue.lower()
    if any(sig in v for sig in BOOK_VENUE_SIGNALS):
        return "book"
    if any(sig in v for sig in ARTICLE_VENUE_SIGNALS):
        return "article"
    # No journal-style "Vol./pp./(issue)" numeric pattern and no recognizable
    # venue at all often means a self-published or small-press book.
    if not re.search(r"\d", v) or v.strip() == "":
        return "book"
    return "article"


def existing_pub_titles(html):
    return [
        normalize_title(re.sub(r"<[^>]+>", "", t))
        for t in re.findall(r'<span class="pub-title"[^>]*>(.*?)</span>', html, re.S)
    ]


def is_already_on_page(norm_title, existing_titles):
    for ex in existing_titles:
        if difflib.SequenceMatcher(None, norm_title, ex).ratio() >= FUZZY_MATCH_THRESHOLD:
            return True
    return False


def build_book_entry(pub):
    safe_title = pub["title"]
    venue_clean = re.sub(r",?\s*\b(19|20)\d{2}\b\s*$", "", pub["venue"]).strip()
    venue_note = f" &mdash; Published by {venue_clean}" if venue_clean else ""
    year = pub["year"] or "n.d."
    return (
        '<div class="pub" style="border-left:4px solid #c9a227;'
        'background:linear-gradient(135deg,#FDF6DC 0%,#fff8e8 100%);padding-left:16px;">'
        f'<span class="pub-title" style="color:#7a5c00;">\U0001F195 Auto-Added &mdash; {safe_title}</span>'
        f'<div class="pub-meta">Book &mdash; <span class="nguyen-name">Dr. Daniel S.W. Nguyen, PhD, DTM</span> '
        f'({year}){venue_note} &mdash; Published in English &amp; Vietnamese editions. '
        f'<em>Detected automatically from Google Scholar — refine this description anytime.</em> '
        f'<a href="{pub["link"]}" target="_blank">View on Scholar</a></div></div>\n'
    )


def build_article_entry(pub):
    safe_title = pub["title"]
    venue = pub["venue"] or "Peer-reviewed"
    year = pub["year"] or "n.d."
    return (
        '<div class="pub"><span class="pub-title">\U0001F195 Auto-Added &mdash; '
        f'{safe_title}</span><div class="pub-meta">{venue} &mdash; Peer-reviewed ({year}) '
        f'&middot; <em>Detected automatically from Google Scholar — refine this description anytime.</em> '
        f'<a href="{pub["link"]}" target="_blank">View on Scholar</a></div></div>\n'
    )


def bump_counter_everywhere(html, old_val, new_val, skip_if_followed_by=None):
    """
    Replace every standalone "{old_val}+" with "{new_val}+", optionally
    skipping instances immediately followed by a given substring (to dodge
    known false positives, e.g. "15+ concurrent institutional...").
    Also updates any data-count="{old_val}" attribute to the new value.
    """
    if old_val == new_val:
        return html, 0
    pattern = re.compile(r"(?<!\d)" + re.escape(str(old_val)) + r"\+")
    count = 0

    def _sub(m):
        nonlocal count
        tail = html[m.end():m.end() + 20]
        if skip_if_followed_by and tail.lstrip().startswith(skip_if_followed_by):
            return m.group(0)
        count += 1
        return f"{new_val}+"

    html = pattern.sub(_sub, html)
    html = html.replace(f'data-count="{old_val}"', f'data-count="{new_val}"')
    return html, count


def run_publications_job(html, today):
    try:
        pub_meta, _ = read_json_block(html, "publication-data")
    except RuntimeError as e:
        log(f"ERROR (publications job): {e}")
        return html, False

    try:
        publist_html = fetch_html(SCHOLAR_PUBLIST_URL)
    except requests.RequestException as e:
        log(f"WARNING (publications job): could not reach Google Scholar ({e}); skipping")
        return html, False

    soup = BeautifulSoup(publist_html, "html.parser")
    scraped = parse_publication_list(soup)
    if not scraped:
        log("WARNING (publications job): could not parse publication list "
            "(Scholar markup may have changed, or request was blocked); skipping")
        return html, False

    known = pub_meta.get("known", {})
    existing_titles = existing_pub_titles(html)

    new_books, new_articles = [], []
    for pub in scraped:
        if pub["key"] in known:
            continue
        norm = normalize_title(pub["title"])
        if is_already_on_page(norm, existing_titles):
            # Already hand-written on the page (legacy entry pre-dating this
            # script) — just record it as known so we stop re-checking it.
            known[pub["key"]] = {"title": pub["title"], "type": "existing"}
            continue
        kind = classify_publication(pub["title"], pub["venue"])
        if kind == "book":
            new_books.append(pub)
        else:
            new_articles.append(pub)

    if not new_books and not new_articles:
        log("Publications job: no new books or articles found.")
        html, _ = write_json_block(html, "publication-data", pub_meta)
        return html, False

    changed = False

    if new_books:
        block = "".join(build_book_entry(p) for p in new_books)
        new_html, n = re.subn(
            r"(<!-- NEW_BOOKS_ANCHOR -->)",
            lambda m: m.group(1) + "\n" + block,
            html, count=1,
        )
        if n:
            html = new_html
            changed = True
            old_count = pub_meta.get("book_count", 0)
            new_count = old_count + BOOK_COUNT_INCREMENT * len(new_books)
            html, replaced = bump_counter_everywhere(html, old_count, new_count)
            log(f"Added {len(new_books)} new book(s), bumped book count "
                f"{old_count}+ -> {new_count}+ ({replaced} mentions)")
            pub_meta["book_count"] = new_count
        else:
            log("WARNING (publications job): NEW_BOOKS_ANCHOR not found; "
                "new books detected but not inserted")

    if new_articles:
        block = "".join(build_article_entry(p) for p in new_articles)
        new_html, n = re.subn(
            r"(<!-- NEW_ARTICLES_ANCHOR -->)",
            lambda m: m.group(1) + "\n" + block,
            html, count=1,
        )
        if n:
            html = new_html
            changed = True
            old_count = pub_meta.get("article_count", 0)
            new_count = old_count + ARTICLE_COUNT_INCREMENT * len(new_articles)
            html, replaced = bump_counter_everywhere(
                html, old_count, new_count, skip_if_followed_by="concurrent"
            )
            log(f"Added {len(new_articles)} new article(s), bumped article count "
                f"{old_count}+ -> {new_count}+ ({replaced} mentions)")
            pub_meta["article_count"] = new_count
        else:
            log("WARNING (publications job): NEW_ARTICLES_ANCHOR not found; "
                "new articles detected but not inserted")

    for pub in new_books + new_articles:
        known[pub["key"]] = {
            "title": pub["title"],
            "type": "book" if pub in new_books else "article",
            "added": today.isoformat(),
        }
    pub_meta["known"] = known
    html, _ = write_json_block(html, "publication-data", pub_meta)

    return html, changed


# ============================================================================
# MAIN
# ============================================================================

def main():
    if len(sys.argv) != 2:
        log("Usage: update_citations.py path/to/index.html")
        sys.exit(1)
    path = sys.argv[1]
    today = date.today()

    with open(path, "r", encoding="utf-8") as f:
        html = f.read()

    any_changed = False

    html, changed = run_citations_job(html, today)
    any_changed = any_changed or changed

    html, changed = run_publications_job(html, today)
    any_changed = any_changed or changed

    if not any_changed:
        log("No changes needed — citations and publications already up to date.")
        sys.exit(0)

    with open(path, "w", encoding="utf-8") as f:
        f.write(html)

    log("index.html updated.")


if __name__ == "__main__":
    main()
