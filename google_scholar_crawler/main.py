"""Fetch Google Scholar citation statistics without third-party scrapers.

Writes results/gs_data.json and results/gs_data_shieldsio.json.
"""

import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

SCHOLAR_ID = os.environ.get("GOOGLE_SCHOLAR_ID") or "UwkfZLkAAAAJ"
BASE_URL = "https://scholar.google.com/citations"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


TOR_SOCKS = os.environ.get("TOR_SOCKS", "127.0.0.1:9050")


def validate_html(html):
    if "gs_captcha" in html or "not a robot" in html.lower() or "unusual traffic" in html.lower():
        raise RuntimeError("Google Scholar returned a CAPTCHA")
    if "gsc_prf_in" not in html:
        raise RuntimeError(f"Unexpected Google Scholar response (length {len(html)})")
    return html


def fetch_direct(url, attempts=2):
    last_error = None
    for attempt in range(attempts):
        req = urllib.request.Request(url, headers=HEADERS)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return validate_html(resp.read().decode("utf-8", errors="replace"))
        except Exception as exc:  # noqa: BLE001 - retry transient/blocking errors
            last_error = exc
            print(f"direct fetch attempt {attempt + 1}/{attempts} failed: {exc}")
            time.sleep(2)
    print(f"direct fetch unavailable, trying Tor SOCKS proxy {TOR_SOCKS}")
    return None


def fetch_via_tor(url, attempts=6):
    last_error = None
    for attempt in range(attempts):
        try:
            cmd = [
                "curl", "-sS", "--socks5-hostname", TOR_SOCKS,
                "-m", "45", "-A", HEADERS["User-Agent"],
                "-H", "Accept-Language: en-US,en;q=0.9",
                "-w", "\n__HTTP_STATUS__%{http_code}",
                url,
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            out = proc.stdout
            code_match = re.search(r"__HTTP_STATUS__(\d+)$", out)
            status = int(code_match.group(1)) if code_match else 0
            html = out[: code_match.start()] if code_match else out
            if proc.returncode != 0:
                raise RuntimeError(proc.stderr.strip()[:200])
            if status != 200:
                raise RuntimeError(f"HTTP {status}")
            return validate_html(html)
        except Exception as exc:  # noqa: BLE001 - retry transient/blocking errors
            last_error = exc
            print(f"tor fetch attempt {attempt + 1}/{attempts} failed: {exc}")
            time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"Failed to fetch {url} directly or via Tor: {last_error}")


def fetch(url):
    html = fetch_direct(url)
    if html is not None:
        return html
    return fetch_via_tor(url)


def text_of(pattern, html, default=""):
    m = re.search(pattern, html, re.S)
    if not m:
        return default
    return re.sub(r"<[^>]+>", "", m.group(1)).strip()


def parse_metrics(html):
    table = re.search(r'<table id="gsc_rsb_st".*?</table>', html, re.S)
    metrics = {
        "citedby": 0, "citedby5y": 0,
        "hindex": 0, "hindex5y": 0,
        "i10index": 0, "i10index5y": 0,
    }
    if not table:
        return metrics
    rows = re.findall(r"<tr>(.*?)</tr>", table.group(0), re.S)
    for row in rows:
        label = text_of(r"<td[^>]*>(.*?)</td>", row).lower()
        nums = re.findall(r'<td class="gsc_rsb_std">(\d+)</td>', row)
        if len(nums) < 2:
            continue
        if "citation" in label:
            metrics["citedby"], metrics["citedby5y"] = int(nums[0]), int(nums[1])
        elif "h-index" in label:
            metrics["hindex"], metrics["hindex5y"] = int(nums[0]), int(nums[1])
        elif "i10-index" in label:
            metrics["i10index"], metrics["i10index5y"] = int(nums[0]), int(nums[1])
    return metrics


def parse_cites_per_year(html):
    years = re.findall(r'class="gsc_g_t"[^>]*>(\d{4})</span>', html)
    counts = re.findall(r'class="gsc_g_al">(\d+)</span>', html)
    if len(years) != len(counts):
        return {}
    return {y: int(c) for y, c in zip(years, counts)}


def parse_publications(html, scholar_id):
    pubs = {}
    for row in re.findall(r'<tr class="gsc_a_tr">(.*?)</tr>', html, re.S):
        m = re.search(r"citation_for_view=([^&\"']+)", row)
        if not m:
            continue
        pub_id = urllib.parse.unquote(m.group(1))
        if ":" not in pub_id:
            pub_id = f"{scholar_id}:{pub_id}"
        count_match = re.search(r'class="gsc_a_ac[^"]*"[^>]*>(.*?)</a>', row, re.S)
        raw_count = re.sub(r"<[^>]+>", "", count_match.group(1)).strip() if count_match else ""
        num_citations = int(raw_count) if raw_count.isdigit() else 0
        cites_match = re.search(r'href="(https://scholar\.google\.com/scholar\?[^"]*cites=\d+)"', row)
        pubs[pub_id] = {
            "num_citations": num_citations,
            "citedby_url": cites_match.group(1).replace("&amp;", "&") if cites_match else "",
            "title": text_of(r'class="gsc_a_at"[^>]*>(.*?)</a>', row),
        }
    return pubs


def crawl():
    encoded_id = urllib.parse.quote(SCHOLAR_ID)
    # Use the default page size: adding pagesize=100 makes Google Scholar
    # answer 403 Forbidden for datacenter IPs such as GitHub Actions runners.
    first_url = f"{BASE_URL}?user={encoded_id}&hl=en"
    first_html = fetch(first_url)

    author = {
        "container_type": "Author",
        "filled": ["basics", "publications", "indices", "counts"],
        "scholar_id": SCHOLAR_ID,
        "source": "AUTHOR_PROFILE_PAGE",
        "name": text_of(r'<div[^>]*id="gsc_prf_in"[^>]*>(.*?)</div>', first_html),
        "affiliation": text_of(r'<div class="gsc_prf_il"[^>]*>(.*?)</div>', first_html),
        "interests": [
            re.sub(r"<[^>]+>", "", x).strip()
            for x in re.findall(r'<a[^>]*class="gsc_prf_inta[^"]*"[^>]*>(.*?)</a>', first_html)
        ],
        "publications": {},
    }
    pic = re.search(r'<img[^>]*src="([^"]+)"[^>]*id="gsc_prf_pup-img"', first_html)
    author["url_picture"] = pic.group(1).replace("&amp;", "&") if pic else ""
    author.update(parse_metrics(first_html))
    author["cites_per_year"] = parse_cites_per_year(first_html)
    author["publications"].update(parse_publications(first_html, SCHOLAR_ID))

    # Follow pagination if the profile has more than one page of publications.
    # Google Scholar's default page size is 20.
    page_size = 20
    seen_ids = set(author["publications"])
    start = page_size
    while len(seen_ids) >= start:
        page_url = f"{BASE_URL}?user={encoded_id}&hl=en&cstart={start}"
        page_html = fetch(page_url)
        page_pubs = parse_publications(page_html, SCHOLAR_ID)
        new_ids = set(page_pubs) - seen_ids
        if not new_ids:
            break
        author["publications"].update({k: page_pubs[k] for k in new_ids})
        seen_ids |= new_ids
        start += page_size

    author["updated"] = str(datetime.now())
    return author


def main():
    author = crawl()
    print(json.dumps(author, indent=2, ensure_ascii=False))
    os.makedirs("results", exist_ok=True)
    with open("results/gs_data.json", "w") as outfile:
        json.dump(author, outfile, ensure_ascii=False)

    shieldio_data = {
        "schemaVersion": 1,
        "label": "citations",
        "message": f"{author['citedby']}",
    }
    with open("results/gs_data_shieldsio.json", "w") as outfile:
        json.dump(shieldio_data, outfile, ensure_ascii=False)


if __name__ == "__main__":
    main()
