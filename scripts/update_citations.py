#!/usr/bin/env python3
"""
update_citations.py
--------------------
Fetches Dr. Nguyen's Google Scholar profile, then updates index.html with:

  1. The total citation count — every "182+" mention in the page (there are
     ~28 of them woven into the prose) gets swapped for the new total, e.g.
     "182+" -> "189+".
  2. The per-year citation bar chart in the "Citations by Year" section.
  3. The "Last updated <Month Year>" label under that chart.

Single source of truth: a small JSON blob embedded in index.html as
  <script type="application/json" id="citation-data">...</script>
This script reads the OLD total from that blob (not by re-scraping the page
text), updates it, and writes the NEW values back into the same blob — so
every run is self-consistent even if Scholar formatting drifts slightly.

Design goals:
  - Never crash the GitHub Action on a scraping hiccup. If Scholar blocks us,
    changes its markup, or returns nonsense, we log a warning and exit 0
    with no file changes, rather than committing garbage or failing the job.
  - Idempotent. Running it twice in a row with unchanged Scholar data is a
    no-op (no commit gets created — see the workflow file).

Usage:
    python scripts/update_citations.py path/to/index.html

Environment variables:
    SCHOLAR_USER_ID   Google Scholar "user=" ID (defaults to the ID already
                       linked in index.html).
"""

import json
import os
import re
import sys
from datetime import date

import requests
from bs4 import BeautifulSoup

SCHOLAR_USER_ID = os.environ.get("SCHOLAR_USER_ID", "oIXHiOsAAAAJ")
SCHOLAR_URL = f"https://scholar.google.com/citations?user={SCHOLAR_USER_ID}&hl=en"

# Google Scholar blocks obvious bot traffic; a normal browser UA is enough
# for the low, monthly request volume this script makes.
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )
}

MAX_YEARS_TO_PLOT = 10  # keep the chart readable; shows the most recent N years

# ---- Chart geometry (must match the CSS in index.html: viewBox 0 0 600 195) ----
CHART_TOP = 20
CHART_BOTTOM = 160
CHART_HEIGHT = CHART_BOTTOM - CHART_TOP
BAR_WIDTH = 40
BAR_STEP = 54
START_X = 40


def log(msg):
    print(f"[update_citations] {msg}", file=sys.stderr)


def fetch_scholar_html():
    resp = requests.get(SCHOLAR_URL, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    return resp.text


def parse_total_citations(soup):
    """All-time citation total from the '#gsc_rsb_st' metrics table."""
    table = soup.find("table", id="gsc_rsb_st")
    if not table:
        return None
    rows = table.find_all("tr")
    if not rows:
        return None
    # First row = "Citations"; first .gsc_rsb_std cell in that row = "All".
    cells = rows[0].find_all("td", class_="gsc_rsb_std")
    if not cells:
        return None
    try:
        return int(cells[0].get_text(strip=True).replace(",", ""))
    except ValueError:
        return None


def parse_per_year_citations(soup):
    """
    Per-year breakdown from the '#gsc_g' bar-chart widget.
    Years live in <span class="gsc_g_t">, counts live in the matching
    <span class="gsc_g_al"> inside the bar anchors. Both lists are emitted
    in the same left-to-right (oldest-to-newest) order by Scholar.
    """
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


def read_metadata(html):
    m = re.search(
        r'<script type="application/json" id="citation-data">\s*(\{.*?\})\s*</script>',
        html, re.S,
    )
    if not m:
        raise RuntimeError("citation-data metadata block not found in index.html")
    return json.loads(m.group(1)), m.span(1)


def build_bars_svg(years_dict):
    years_sorted = sorted(years_dict.keys())[-MAX_YEARS_TO_PLOT:]
    values = [years_dict[y] for y in years_sorted]
    max_val = max(values) if values else 1
    max_val = max(max_val, 1)

    running = 0
    cumulative = []
    for v in values:
        running += v
        cumulative.append(running)
    max_cum = max(cumulative) if cumulative else 1
    max_cum = max(max_cum, 1)

    bar_groups = []
    poly_points = []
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


def apply_updates(html, old_total, new_total, years_dict, today):
    changed = False

    # 1. Swap every "182+" -> "189+" style mention across the page.
    if new_total and new_total != old_total:
        pattern = re.compile(r"(?<!\d)" + re.escape(str(old_total)) + r"\+")
        html, n = pattern.subn(f"{new_total}+", html)
        log(f"Replaced {n} citation-total mentions ({old_total}+ -> {new_total}+)")
        changed = changed or n > 0

    # 2. Regenerate the per-year bar chart, if we got usable data.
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
            log("WARNING: CITATION_BARS markers not found; chart left unchanged")

    # 3. Update the "Last updated" label.
    label = f"Source: Google Scholar profile &middot; Last updated {today.strftime('%B %Y')}"
    new_html, n = re.subn(
        r'(<span class="cite-timeline-header-sub" id="cite-last-updated">).*?(</span>)',
        lambda m: m.group(1) + label + m.group(2),
        html,
    )
    if n:
        html = new_html
        changed = True

    # 4. Rewrite the metadata block (single source of truth for next run).
    new_meta = {
        "total": new_total if new_total else old_total,
        "updated": today.isoformat(),
        "years": {str(y): v for y, v in sorted(years_dict.items())} or None,
    }
    if not new_meta["years"]:
        # keep prior years if scraping the chart failed this run
        old_meta, _ = read_metadata(html)
        new_meta["years"] = old_meta.get("years", {})
    new_meta_json = json.dumps(new_meta)
    html, n = re.subn(
        r'(<script type="application/json" id="citation-data">\s*)\{.*?\}(\s*</script>)',
        lambda m: m.group(1) + new_meta_json + m.group(2),
        html, flags=re.S,
    )
    changed = changed or n > 0

    return html, changed


def main():
    if len(sys.argv) != 2:
        log("Usage: update_citations.py path/to/index.html")
        sys.exit(1)
    path = sys.argv[1]

    with open(path, "r", encoding="utf-8") as f:
        html = f.read()

    try:
        old_meta, _ = read_metadata(html)
    except RuntimeError as e:
        log(f"ERROR: {e}")
        sys.exit(1)
    old_total = old_meta.get("total")

    try:
        scholar_html = fetch_scholar_html()
    except requests.RequestException as e:
        log(f"WARNING: could not reach Google Scholar ({e}); leaving file unchanged")
        sys.exit(0)

    soup = BeautifulSoup(scholar_html, "html.parser")
    new_total = parse_total_citations(soup)
    years_dict = parse_per_year_citations(soup)

    if new_total is None:
        log("WARNING: could not parse citation total (Scholar markup may have "
            "changed, or the request was blocked/CAPTCHA'd); leaving file unchanged")
        sys.exit(0)

    if new_total < (old_total or 0):
        # Citation counts should only ever go up. A drop almost certainly means
        # we scraped a malformed/blocked page rather than a real decrease.
        log(f"WARNING: scraped total ({new_total}) is lower than stored total "
            f"({old_total}); this looks like a bad scrape, not a real change. "
            f"Leaving file unchanged.")
        sys.exit(0)

    today = date.today()
    new_html, changed = apply_updates(html, old_total, new_total, years_dict, today)

    if not changed:
        log("No changes needed — citation data already up to date.")
        sys.exit(0)

    with open(path, "w", encoding="utf-8") as f:
        f.write(new_html)

    log(f"Updated index.html: total {old_total}+ -> {new_total}+, "
        f"{len(years_dict)} year(s) of data, updated {today.isoformat()}.")


if __name__ == "__main__":
    main()
