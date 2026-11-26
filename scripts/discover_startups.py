"""Lightweight weekly startup auto-discovery for ``data/startups.csv``.

Queries free, zero-auth public launch feeds (Hacker News Show HN + GitHub
public repository search), filters for standalone product domains, classifies
each startup into a clean niche category, verifies the homepage responds with
HTTP 200 HTML, and appends new discoveries while strictly capping the CSV at
25 startups total.
"""

from __future__ import annotations

import argparse
import csv
import logging
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CSV_PATH = ROOT_DIR / "data" / "startups.csv"

MAX_TOTAL_STARTUPS = 25
DEFAULT_MAX_NEW_PER_RUN = 5
REQUEST_TIMEOUT_SECONDS = 10.0
VERIFY_DELAY_SECONDS = 1.0

USER_AGENT = (
    "RankUpsBot/1.0 (+https://github.com/rank-ups/rank-ups; "
    "public-discovery)"
)

EXCLUDED_DOMAINS = {
    "github.com",
    "gist.github.com",
    "gitlab.com",
    "bitbucket.org",
    "x.com",
    "twitter.com",
    "linkedin.com",
    "youtube.com",
    "youtu.be",
    "medium.com",
    "substack.com",
    "dev.to",
    "reddit.com",
    "news.ycombinator.com",
    "producthunt.com",
    "docs.google.com",
    "drive.google.com",
    "notion.so",
    "arxiv.org",
    "huggingface.co",
    "npmjs.com",
    "pypi.org",
    "vercel.app",
    "localhost",
    "127.0.0.1",
}

NICHE_RULES: list[tuple[tuple[str, ...], str]] = [
    (("observability", "eval", "tracing", "telemetry", "monitor", "llmops"), "AI Observability"),
    (("scrape", "scraping", "crawl", "crawler", "extract", "markdown", "rag data"), "AI Data & Scraping"),
    (("voice", "speech", "audio", "tts", "stt", "call agent"), "Voice AI"),
    (("agent", "sandbox", "browser", "autonomous", "multi-agent", "workflow"), "AI Agent Infra"),
    (("docs", "documentation", "readme", "wiki", "knowledge base"), "DevDocs & AI"),
    (("code", "ide", "copilot", "debug", "pull request", "testing", "refactor"), "AI Coding"),
    (("api", "sdk", "webhook", "auth", "rate limit", "gateway", "email"), "Developer APIs"),
    (("cli", "deploy", "infra", "database", "open-source", "developer"), "Developer Tools"),
    (("design", "video", "image", "ui", "figma", "3d"), "AI Design & Media"),
]

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("rank_ups_discover")


def normalize_domain(url: str) -> str:
    """Return canonical lowercase domain without leading ``www.``."""
    parsed = urlparse(url if url.startswith(("http://", "https://")) else f"https://{url}")
    return parsed.netloc.lower().removeprefix("www.").split(":")[0]


def normalize_homepage_url(url: str) -> str:
    """Reduce a candidate URL to its clean scheme + netloc root."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    return f"{parsed.scheme}://{parsed.netloc}".rstrip("/")


def is_valid_product_domain(url: str) -> bool:
    """Reject social links, code hosts, blogs, and non-product URLs."""
    domain = normalize_domain(url)
    if not domain or "." not in domain:
        return False
    if domain in EXCLUDED_DOMAINS:
        return False
    return not any(domain.endswith(f".{blocked}") for blocked in EXCLUDED_DOMAINS)


def slugify(name: str) -> str:
    """Generate a clean lowercase slug suitable for ``startups.csv``."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug[:40] or "startup"


def infer_niche(name: str, notes: str) -> str:
    """Deterministically infer a clean niche category from text."""
    haystack = f"{name} {notes}".lower()
    for keywords, niche in NICHE_RULES:
        if any(kw in haystack for kw in keywords):
            return niche
    return "Indie AI SaaS"


def clean_hn_title(raw_title: str) -> tuple[str, str]:
    """Split ``Show HN: Name – tagline`` into (name, notes)."""
    cleaned = re.sub(r"^show\s+hn:\s*", "", raw_title.strip(), flags=re.IGNORECASE)
    for sep in (" – ", " — ", " - ", ": "):
        if sep in cleaned:
            left, right = cleaned.split(sep, 1)
            name = left.strip()[:48]
            notes = right.strip()[:140]
            if name:
                return name, notes
    words = cleaned.split()
    name = " ".join(words[:3])[:48] if words else "AI Startup"
    return name, cleaned[:140]


AI_RELEVANCE_RE = re.compile(
    r"\b(ai|llm|llms|gpt|agent|agents|rag|copilot|voice|ml|mcp|inference|eval|embedding)\b",
    re.IGNORECASE,
)


def fetch_hn_candidates(client: httpx.Client) -> list[dict[str, str]]:
    """Fetch recent Show HN AI product launches from Algolia HN API."""
    url = "https://hn.algolia.com/api/v1/search_by_date?query=AI&tags=show_hn&hitsPerPage=30"
    candidates: list[dict[str, str]] = []
    try:
        resp = client.get(url)
        resp.raise_for_status()
        hits = resp.json().get("hits", [])
        for hit in hits:
            raw_url = str(hit.get("url") or "").strip()
            raw_title = str(hit.get("title") or "").strip()
            points = int(hit.get("points") or 0)
            if not raw_url or not raw_title or points < 5:
                continue
            if not AI_RELEVANCE_RE.search(raw_title):
                continue
            root_url = normalize_homepage_url(raw_url)
            if not root_url or not is_valid_product_domain(root_url):
                continue
            name, notes = clean_hn_title(raw_title)
            candidates.append(
                {
                    "name": name,
                    "website": root_url,
                    "niche": infer_niche(name, notes),
                    "notes": notes or "Discovered via Show HN",
                }
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Show HN discovery failed (%s); skipping source.", exc)
    return candidates


def fetch_github_candidates(client: httpx.Client) -> list[dict[str, str]]:
    """Fetch trending public AI repositories that link a standalone product homepage."""
    url = (
        "https://api.github.com/search/repositories"
        "?q=topic:ai+stars:>250+archived:false&sort=updated&order=desc&per_page=15"
    )
    candidates: list[dict[str, str]] = []
    try:
        resp = client.get(url, headers={"Accept": "application/vnd.github+json"})
        resp.raise_for_status()
        items = resp.json().get("items", [])
        for repo in items:
            homepage = str(repo.get("homepage") or "").strip()
            if not homepage:
                continue
            if not homepage.startswith(("http://", "https://")):
                homepage = f"https://{homepage}"
            root_url = normalize_homepage_url(homepage)
            if not root_url or not is_valid_product_domain(root_url):
                continue
            raw_name = str(repo.get("name") or "").strip().replace("-", " ").title()
            desc = str(repo.get("description") or "").strip()[:140]
            candidates.append(
                {
                    "name": raw_name[:48] or "AI Tool",
                    "website": root_url,
                    "niche": infer_niche(raw_name, desc),
                    "notes": desc or "Discovered via GitHub AI",
                }
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("GitHub discovery failed (%s); skipping source.", exc)
    return candidates


def verify_candidate_homepage(
    client: httpx.Client,
    candidate: dict[str, str],
) -> dict[str, str] | None:
    """Confirm candidate returns 200 OK HTML and enrich blank notes if available."""
    try:
        resp = client.get(candidate["website"])
        if resp.status_code != 200:
            return None
        ctype = resp.headers.get("content-type", "").lower()
        if ctype and "html" not in ctype and "text" not in ctype:
            return None
        soup = BeautifulSoup(resp.text[:50000], "html.parser")
        desc_tag = soup.find("meta", attrs={"name": re.compile(r"^description$", re.I)})
        meta_desc = " ".join(str(desc_tag.get("content", "")).split()) if desc_tag else ""
        notes = candidate["notes"]
        if len(notes) < 20 and len(meta_desc) >= 20:
            notes = meta_desc[:140]
        final_root = normalize_homepage_url(str(resp.url)) or candidate["website"]
        return {
            "name": candidate["name"],
            "website": final_root,
            "niche": infer_niche(candidate["name"], f"{notes} {meta_desc}"),
            "notes": notes,
        }
    except Exception:  # noqa: BLE001
        return None


def load_existing_rows(csv_path: Path) -> list[dict[str, str]]:
    """Read existing rows from ``data/startups.csv``."""
    if not csv_path.exists():
        return []
    rows: list[dict[str, str]] = []
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            row_id = (row.get("id") or "").strip()
            name = (row.get("name") or "").strip()
            website = (row.get("website") or "").strip()
            if not row_id or not name or not website:
                continue
            rows.append(
                {
                    "id": row_id,
                    "name": name,
                    "website": website,
                    "niche": (row.get("niche") or "Indie AI SaaS").strip(),
                    "notes": (row.get("notes") or "").strip(),
                }
            )
    return rows


def write_rows(csv_path: Path, rows: list[dict[str, str]]) -> None:
    """Write rows safely back to ``data/startups.csv``."""
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=["id", "name", "website", "niche", "notes"]
        )
        writer.writeheader()
        writer.writerows(rows)


def discover_and_update_csv(
    csv_path: Path = DEFAULT_CSV_PATH,
    max_total: int = MAX_TOTAL_STARTUPS,
    max_new: int = DEFAULT_MAX_NEW_PER_RUN,
    verify_delay: float = VERIFY_DELAY_SECONDS,
    transport: httpx.BaseTransport | None = None,
) -> list[dict[str, str]]:
    """Discover new AI/indie startups and append up to ``max_total`` (25)."""
    existing = load_existing_rows(csv_path)
    if len(existing) >= max_total:
        logger.info(
            "Startup list already at cap (%d/%d). Skipping discovery.",
            len(existing),
            max_total,
        )
        return existing[:max_total]

    slots_remaining = min(max_new, max_total - len(existing))
    seen_domains = {normalize_domain(row["website"]) for row in existing}
    seen_ids = {row["id"] for row in existing}

    client_kwargs: dict[str, Any] = {
        "headers": {"User-Agent": USER_AGENT},
        "timeout": httpx.Timeout(REQUEST_TIMEOUT_SECONDS),
        "follow_redirects": True,
    }
    if transport is not None:
        client_kwargs["transport"] = transport

    added: list[dict[str, str]] = []
    with httpx.Client(**client_kwargs) as client:
        pool = fetch_hn_candidates(client) + fetch_github_candidates(client)
        for idx, candidate in enumerate(pool):
            if len(added) >= slots_remaining:
                break
            domain = normalize_domain(candidate["website"])
            if not domain or domain in seen_domains:
                continue

            if idx > 0 and verify_delay > 0:
                time.sleep(verify_delay)

            verified = verify_candidate_homepage(client, candidate)
            if not verified:
                continue

            verified_domain = normalize_domain(verified["website"])
            if verified_domain in seen_domains:
                continue

            base_id = slugify(verified["name"])
            cand_id = base_id
            suffix = 2
            while cand_id in seen_ids:
                cand_id = f"{base_id}-{suffix}"
                suffix += 1

            seen_domains.add(verified_domain)
            seen_ids.add(cand_id)
            added.append(
                {
                    "id": cand_id,
                    "name": verified["name"],
                    "website": verified["website"],
                    "niche": verified["niche"],
                    "notes": verified["notes"],
                }
            )
            logger.info("Discovered new startup: %s (%s) [%s]", verified["name"], verified["website"], verified["niche"])

    updated = (existing + added)[:max_total]
    if added:
        write_rows(csv_path, updated)
        logger.info("Added %d startup(s). Total in %s: %d/%d", len(added), csv_path, len(updated), max_total)
    else:
        logger.info("No new verified startups added. Total remains %d/%d", len(updated), max_total)
    return updated


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Auto-discover AI/indie startups up to cap of 25.")
    parser.add_argument("--csv", type=Path, default=DEFAULT_CSV_PATH, help="Path to startups.csv")
    parser.add_argument("--max-total", type=int, default=MAX_TOTAL_STARTUPS, help="Hard cap on total rows")
    parser.add_argument("--max-new", type=int, default=DEFAULT_MAX_NEW_PER_RUN, help="Max new additions per run")
    parser.add_argument("--delay", type=float, default=VERIFY_DELAY_SECONDS, help="Seconds delay between verifications")
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    discover_and_update_csv(
        csv_path=args.csv,
        max_total=min(args.max_total, MAX_TOTAL_STARTUPS),
        max_new=max(0, args.max_new),
        verify_delay=max(0.0, args.delay),
    )
