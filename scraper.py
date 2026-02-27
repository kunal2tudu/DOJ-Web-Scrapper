"""
DOJ Epstein – Full Disclosure Scraper
======================================
Downloads PDFs from ALL 12 data sets at:
  https://www.justice.gov/epstein/doj-disclosures

Each data set has multiple listing pages (e.g., data-set-1 has 63 pages).
The last page number is detected automatically from the pagination links.

Strategy:
  1. Launch a headful Playwright browser, visit a PDF URL to hit the
     Akamai bot check ("I am not a robot") → then click "Yes" on the
     DOJ age gate.  These two steps produce valid authorization cookies.
  2. Use Playwright's APIRequestContext (shares the same cookie jar)
     for all listing + download requests.  No cookie-transfer issues.

Anti-ban measures:
  - Real Chromium browser for auth (avoids headless fingerprinting)
  - Realistic User-Agent + browser headers
  - Random delay between every page/file request
  - Resume support: skips files already downloaded (checks %PDF magic bytes)
  - Exponential back-off on network errors
"""

import re
import time
import random
import logging
import argparse
from pathlib import Path
from urllib.parse import urljoin, urlparse, unquote

from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

# ─── Configuration ───────────────────────────────────────────────────────────

BASE_DOMAIN   = "https://www.justice.gov"
DISCLOSURES   = "https://www.justice.gov/epstein/doj-disclosures"

# File types to download (DOJ releases PDFs, audio, and video files)
SUPPORTED_EXT = {
    # Documents
    ".pdf",
    # Audio
    ".mp3", ".wav", ".m4a", ".ogg", ".flac", ".aac", ".wma",
    # Video
    ".mp4", ".mov", ".avi", ".mkv", ".wmv", ".webm", ".m4v",
}

# All 12 dataset listing base URLs
DATASETS = [
    f"{DISCLOSURES}/data-set-{i}-files" for i in range(1, 13)
]

OUTPUT_DIR  = Path("downloads")
LOG_FILE    = "scraper.log"

USER_AGENT  = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/122.0.0.0 Safari/537.36"
)

MIN_DELAY   = 2.0          # seconds between page fetches
MAX_DELAY   = 5.0
DL_DELAY    = (1.0, 3.0)   # seconds between individual PDF downloads
MAX_RETRIES = 4

# ─── Logging ─────────────────────────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
        logging.StreamHandler(),
    ],
)
log = logging.getLogger(__name__)

stats = {"downloaded": 0, "skipped": 0, "failed": 0}

# ─── Helpers ─────────────────────────────────────────────────────────────────

def is_valid_download(path: Path) -> bool:
    """Return True if file exists, is non-empty, and (for PDFs) starts with %PDF."""
    if not path.exists() or path.stat().st_size == 0:
        return False
    if path.suffix.lower() == ".pdf":
        with open(path, "rb") as f:
            return f.read(4) == b"%PDF"
    return True  # audio/other files: just check they're non-empty


def extract_file_links(html: str) -> list[str]:
    """Return all unique downloadable file hrefs found on a listing page."""
    soup = BeautifulSoup(html, "lxml")
    seen, unique = set(), []
    for tag in soup.find_all("a", href=True):
        href = tag["href"]
        ext = "." + href.lower().rsplit(".", 1)[-1] if "." in href else ""
        if ext in SUPPORTED_EXT:
            full = urljoin(BASE_DOMAIN, href)
            if full not in seen:
                seen.add(full)
                unique.append(full)
    return unique


def detect_last_page(html: str) -> int:
    """
    Parse the pagination to find the true last page number.
    The DOJ site uses ?page=N (0-indexed).

    The visible page buttons only show 1–9, so scanning all links could
    miss the real last page.  We specifically check the 'Last' link first,
    then fall back to scanning all ?page=N links.
    """
    soup = BeautifulSoup(html, "lxml")

    # Priority: look for the "Last" pagination link
    for tag in soup.find_all("a", href=True):
        if tag.get_text(strip=True).lower() in ("last", "»", "last »"):
            m = re.search(r"[?&]page=(\d+)", tag["href"])
            if m:
                return int(m.group(1))

    # Fallback: highest ?page=N seen among all links
    max_page = 0
    for tag in soup.find_all("a", href=True):
        m = re.search(r"[?&]page=(\d+)", tag["href"])
        if m:
            max_page = max(max_page, int(m.group(1)))
    return max_page


def fetch_html(api, url: str, referer: str = DISCLOSURES) -> str | None:
    """Fetch a page via Playwright APIRequestContext with retries."""
    headers = {
        "Referer": referer,
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "same-origin",
        "Sec-Fetch-User": "?1",
    }
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            resp = api.get(url, timeout=30_000, headers=headers)
            if resp.status == 429:
                wait = 60 * attempt
                log.warning("Rate-limited (429). Sleeping %ds…", wait)
                time.sleep(wait)
                continue
            if not resp.ok:
                raise Exception(f"HTTP {resp.status}")
            return resp.text()
        except Exception as exc:
            wait = 2 ** attempt + random.uniform(0, 2)
            log.warning("Attempt %d/%d failed (%s): %s – retry in %.1fs",
                        attempt, MAX_RETRIES, url, exc, wait)
            time.sleep(wait)
    log.error("Giving up on %s", url)
    return None


# ─── Estimate helpers ────────────────────────────────────────────────────────

# Average size heuristics per file type (bytes) – rough but useful for planning
_SIZE_HINTS = {
    ".pdf":  400 * 1024,        # ~400 KB
    ".mp3":  5   * 1024 * 1024, # ~5 MB
    ".wav":  30  * 1024 * 1024, # ~30 MB
    ".m4a":  5   * 1024 * 1024,
    ".ogg":  4   * 1024 * 1024,
    ".flac": 25  * 1024 * 1024,
    ".aac":  4   * 1024 * 1024,
    ".wma":  5   * 1024 * 1024,
    ".mp4":  150 * 1024 * 1024, # ~150 MB
    ".mov":  200 * 1024 * 1024,
    ".avi":  200 * 1024 * 1024,
    ".mkv":  150 * 1024 * 1024,
    ".wmv":  100 * 1024 * 1024,
    ".webm": 80  * 1024 * 1024,
    ".m4v":  150 * 1024 * 1024,
}
_DEFAULT_SIZE = 400 * 1024  # fallback


def _estimate(urls: list[str]) -> tuple[float, float]:
    """
    Return (estimated_bytes, estimated_seconds) for a list of file URLs.
    Time estimate assumes ~2s average delay per file.
    """
    total_bytes = sum(
        _SIZE_HINTS.get("." + u.lower().rsplit(".", 1)[-1], _DEFAULT_SIZE)
        for u in urls
    )
    total_seconds = len(urls) * 2.0  # 2s avg delay per file
    return total_bytes, total_seconds


def _fmt_bytes(b: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if b < 1024:
            return f"{b:.1f} {unit}"
        b /= 1024
    return f"{b:.1f} PB"


def _fmt_time(seconds: float) -> str:
    s = int(seconds)
    parts = []
    if s >= 86400:
        parts.append(f"{s // 86400}d")
        s %= 86400
    if s >= 3600:
        parts.append(f"{s // 3600}h")
        s %= 3600
    if s >= 60:
        parts.append(f"{s // 60}m")
        s %= 60
    if s or not parts:
        parts.append(f"{s}s")
    return " ".join(parts)


def _confirm(ds_label: str, urls: list[str]) -> bool:
    """
    Print a summary for the dataset and ask the user to confirm download.
    Returns True if the user says yes.
    """
    est_bytes, est_secs = _estimate(urls)

    # Break down by file type
    from collections import Counter
    counts = Counter("." + u.lower().rsplit(".", 1)[-1] for u in urls)

    print()
    print("─" * 55)
    print(f"  Dataset  : {ds_label}")
    print(f"  Files    : {len(urls):,}")
    for ext, cnt in sorted(counts.items()):
        print(f"             {cnt:>6,} × {ext}")
    print(f"  Est. size: {_fmt_bytes(est_bytes)}  (rough heuristic)")
    print(f"  Est. time: {_fmt_time(est_secs)}  (~2s/file with polite delays)")
    print("─" * 55)

    while True:
        ans = input(f"  Download {ds_label}? [y/n/q to quit all]: ").strip().lower()
        if ans in ("y", "yes"):
            return True
        if ans in ("n", "no"):
            print(f"  Skipping {ds_label}.")
            return False
        if ans in ("q", "quit"):
            print("  Quitting.")
            raise SystemExit(0)
        print("  Please enter y, n, or q.")


# ─── Core scraper ─────────────────────────────────────────────────────────────

def scrape_dataset(api, dataset_url: str, output_dir: Path,
                   dry_run: bool = False,
                   dataset_name: str = "dataset") -> list[str]:
    """
    Scrape all pages of one dataset listing and collect file URLs.
    If a links cache file exists, ask the user if they want to use it
    to skip fetching pages. Returns the list of unique URLs.
    """
    links_file = output_dir / "links.txt"
    if links_file.exists():
        while True:
            ans = input(f"  [Cache] Found existing links for {dataset_name}. Use cached URLs? [y/n]: ").strip().lower()
            if ans in ("y", "yes"):
                urls = [line.strip() for line in links_file.read_text(encoding="utf-8").splitlines() if line.strip()]
                log.info("  Loaded %d URLs from cache.", len(urls))
                return urls
            if ans in ("n", "no"):
                break
            print("  Please enter y or n.")

    # Probe page 0 to discover total page count
    page0_url = f"{dataset_url}?page=0"
    log.info("  Probing page count for %s …", dataset_url)
    html0 = fetch_html(api, page0_url)
    if html0 is None:
        log.error("  Could not fetch dataset listing: %s", dataset_url)
        return []

    last_page = detect_last_page(html0)
    log.info("  → %d pages detected (0 – %d)", last_page + 1, last_page)

    all_links: list[str] = extract_file_links(html0)

    for page_num in range(1, last_page + 1):
        url = f"{dataset_url}?page={page_num}"
        log.info("  [Page %d/%d] %s", page_num, last_page, url)
        html = fetch_html(api, url)
        if html is None:
            log.error("  Skipping page %d (fetch failed).", page_num)
            continue
        links = extract_file_links(html)
        log.info("    Found %d file links.", len(links))
        all_links.extend(links)

        if page_num < last_page:
            time.sleep(random.uniform(MIN_DELAY, MAX_DELAY))

    # Deduplicate
    seen: set[str] = set()
    unique = [u for u in all_links if not (u in seen or seen.add(u))]  # type: ignore
    log.info("  Dataset total: %d unique file URLs.", len(unique))

    # Save to cache
    output_dir.mkdir(parents=True, exist_ok=True)
    links_file.write_text("\n".join(unique), encoding="utf-8")
    log.info("  Saved URLs to cache: %s", links_file)

    return unique


AUTH_URL = "https://www.justice.gov/epstein/files/DataSet%201/EFTA00000001.pdf"


def do_auth(ctx) -> None:
    """
    Open a new browser page, navigate through the Akamai bot check
    and the DOJ age gate so fresh authorization cookies are set on `ctx`.
    The page is closed afterwards – only the cookies matter.
    """
    log.info("(Re-)authenticating via browser…")
    bpage = ctx.new_page()
    try:
        bpage.goto(AUTH_URL, wait_until="domcontentloaded", timeout=30_000)

        # Step A – Akamai "I am not a robot"
        robot_btn = bpage.locator("input[value='I am not a robot']")
        if robot_btn.count() > 0:
            robot_btn.click()
            log.info("Clicked 'I am not a robot'. Waiting for age-verify page…")
            try:
                bpage.wait_for_url("**/age-verify**", timeout=10_000)
            except PWTimeout:
                log.info("age-verify page not detected – continuing.")

        # Step B – DOJ age gate "Yes"
        try:
            yes_btn = bpage.get_by_role("link", name="Yes").or_(
                          bpage.get_by_role("button", name="Yes"))
            yes_btn.first.click(timeout=8_000)
            log.info("Clicked 'Yes' on age gate.")
            bpage.wait_for_load_state("domcontentloaded", timeout=15_000)
            time.sleep(2)
        except PWTimeout:
            log.info("No 'Yes' button found – may already be verified.")

        cookies_set = [c["name"] for c in ctx.cookies()]
        log.info("Auth complete. Cookies: %s", cookies_set)
    finally:
        bpage.close()


# How many consecutive auth-failed responses before we re-authenticate
REAUTH_THRESHOLD = 3


def download_pdfs(ctx, pdf_urls: list[str], output_dir: Path, label: str):
    """Download a list of file URLs into output_dir.
    Re-authenticates automatically if the session expires mid-download.
    """
    api = ctx.request
    total = len(pdf_urls)
    consecutive_auth_failures = 0

    for i, url in enumerate(pdf_urls, 1):
        filename = unquote(urlparse(url).path.split("/")[-1])
        dest = output_dir / filename

        if is_valid_download(dest):
            log.info("[%s %d/%d] Skipping (exists): %s", label, i, total, filename)
            stats["skipped"] += 1
            consecutive_auth_failures = 0
            continue

        time.sleep(random.uniform(*DL_DELAY))

        success = False
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                resp = api.get(url, timeout=60_000)
                if resp.status == 429:
                    time.sleep(60 * attempt)
                    continue
                if not resp.ok:
                    raise Exception(f"HTTP {resp.status}")

                content = resp.body()

                # Detect auth-expired HTML redirect
                content_type = resp.headers.get("content-type", "")
                if "text/html" in content_type:
                    consecutive_auth_failures += 1
                    log.warning(
                        "[%s %d/%d] Auth-expired HTML for %s "
                        "(consecutive: %d/%d).",
                        label, i, total, filename,
                        consecutive_auth_failures, REAUTH_THRESHOLD
                    )
                    if consecutive_auth_failures >= REAUTH_THRESHOLD:
                        log.info("Re-auth threshold hit – refreshing session…")
                        do_auth(ctx)
                        api = ctx.request  # refresh reference
                        consecutive_auth_failures = 0
                    break  # retry this file on next outer loop iteration via failed count

                # Good response – save it
                consecutive_auth_failures = 0
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(content)
                log.info("[%s %d/%d] ✔ %s  (%.1f KB)",
                         label, i, total, filename, dest.stat().st_size / 1024)
                stats["downloaded"] += 1
                success = True
                break

            except Exception as exc:
                wait = 2 ** attempt + random.uniform(0, 2)
                log.warning("Attempt %d/%d failed for %s: %s – retry in %.1fs",
                            attempt, MAX_RETRIES, filename, exc, wait)
                time.sleep(wait)

        if not success:
            log.error("[%s] ✘ Failed: %s", label, filename)
            stats["failed"] += 1


# ─── Main ────────────────────────────────────────────────────────────────────

def run(dataset_indices: list[int] | None = None,
        output_dir: Path = OUTPUT_DIR,
        dry_run: bool = False):

    # Which datasets to scrape (1-indexed, matching DOJ naming)
    if dataset_indices:
        targets = [DATASETS[i - 1] for i in dataset_indices if 1 <= i <= 12]
    else:
        targets = DATASETS   # all 12

    output_dir.mkdir(parents=True, exist_ok=True)

    log.info("=" * 65)
    log.info("DOJ Epstein Scraper – %d dataset(s)", len(targets))
    log.info("Output directory   : %s", output_dir.resolve())
    log.info("=" * 65)

    with sync_playwright() as pw:
        # ── Browser: pass the two-step gate once for the whole session ─────
        browser = pw.chromium.launch(
            headless=False,
            args=["--start-maximized"],
        )
        ctx = browser.new_context(
            user_agent=USER_AGENT,
            viewport={"width": 1280, "height": 720},
            locale="en-US",
            extra_http_headers={"Accept-Language": "en-US,en;q=0.9"},
        )
        # ── Initial authentication ─────────────────────────────────────────
        do_auth(ctx)

        # ── Use the same session for all requests ─────────────────────────
        # ── Loop over each dataset ────────────────────────────────────────
        for ds_url in targets:
            ds_num = re.search(r"data-set-(\d+)-files", ds_url)
            ds_label = f"DS{ds_num.group(1)}" if ds_num else ds_url
            ds_outdir = output_dir / (f"data_set_{ds_num.group(1)}" if ds_num else "unknown")

            log.info("")
            log.info("─" * 65)
            log.info("▶  %s  →  %s", ds_label, ds_url)
            log.info("─" * 65)

            file_urls = scrape_dataset(ctx.request, ds_url, ds_outdir,
                                       dry_run=dry_run, dataset_name=ds_label)

            if dry_run:
                links_file = output_dir / f"{ds_label}_links.txt"
                links_file.write_text("\n".join(file_urls), encoding="utf-8")
                log.info("  Dry-run – %d URLs saved to %s", len(file_urls), links_file)
                continue

            # ── Confirmation prompt before downloading ─────────────────────
            if not _confirm(ds_label, file_urls):
                continue

            download_pdfs(ctx, file_urls, ds_outdir, label=ds_label)
            log.info("  %s done – Downloaded: %d  Skipped: %d  Failed: %d",
                     ds_label, stats["downloaded"], stats["skipped"], stats["failed"])

        browser.close()

    log.info("")
    log.info("=" * 65)
    log.info("ALL DONE  |  Downloaded: %d  Skipped: %d  Failed: %d",
             stats["downloaded"], stats["skipped"], stats["failed"])
    log.info("=" * 65)


# ─── Entry point ─────────────────────────────────────────────────────────────

if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Download all PDFs from DOJ Epstein disclosures (all 12 datasets)."
    )
    parser.add_argument(
        "--datasets", type=int, nargs="+", metavar="N",
        help="Which dataset numbers to scrape, e.g. --datasets 1 3 5  (default: all 12)"
    )
    parser.add_argument(
        "--output-dir", type=Path, default=OUTPUT_DIR,
        help="Root folder for downloads (default: ./downloads)"
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Collect PDF URLs only, save to txt files, no downloads"
    )
    args = parser.parse_args()

    run(dataset_indices=args.datasets,
        output_dir=args.output_dir,
        dry_run=args.dry_run)
