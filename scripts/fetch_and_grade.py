"""Weekly public-signal scraper, diff detector, and deterministic grader.

Reads seed startups from ``data/startups.csv``, ethically inspects public web
signals, compares against the most recent snapshot in ``data/snapshots/``,
computes a deterministic 0-100 score across Traction (40), Monetization (35),
and Outreach Readiness (25), and writes:
  - ``data/snapshots/YYYY-MM-DD.json``
  - ``site/data/leaderboard.json``
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Paths & Constants
# ---------------------------------------------------------------------------

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CSV_PATH = ROOT_DIR / "data" / "startups.csv"
DEFAULT_SNAPSHOTS_DIR = ROOT_DIR / "data" / "snapshots"
DEFAULT_LEADERBOARD_PATH = ROOT_DIR / "site" / "data" / "leaderboard.json"

USER_AGENT = (
    "RankUpsBot/1.0 (+https://github.com/rank-ups/rank-ups; "
    "public-signals-only)"
)
REQUEST_TIMEOUT_SECONDS = 10.0
DOMAIN_DELAY_SECONDS = 1.5
MAX_STARTUPS = 25
PUBLIC_PATHS = ("/pricing", "/careers", "/jobs", "/about", "/blog")

BOT_BLOCK_MARKERS = (
    "just a moment...",
    "attention required! | cloudflare",
    "verify you are human",
    "enable javascript and cookies to continue",
)

EMAIL_REGEX = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("rank_ups")


# ---------------------------------------------------------------------------
# Pydantic Models
# ---------------------------------------------------------------------------


class SocialLinks(BaseModel):
    github: str = ""
    x: str = ""
    linkedin: str = ""
    discord_or_community: str = ""
    product_hunt: str = ""


class StartupSignals(BaseModel):
    has_pricing: bool = False
    pricing_url: str = ""
    has_multiple_tiers: bool = False
    has_enterprise_plan: bool = False
    has_self_serve_checkout: bool = False
    has_careers: bool = False
    careers_url: str = ""
    has_blog_or_changelog: bool = False
    blog_url: str = ""
    has_about_or_contact: bool = False
    about_url: str = ""
    has_founder_or_team_visibility: bool = False
    social_links: SocialLinks = Field(default_factory=SocialLinks)
    contact_email: str = ""
    meta_title: str = ""
    meta_description: str = ""
    h1: str = ""


class BreakdownItem(BaseModel):
    criterion: str
    earned: int
    max: int
    passed: bool
    detail: str


class CategoryScores(BaseModel):
    traction: int = Field(ge=0, le=40)
    monetization: int = Field(ge=0, le=35)
    outreach: int = Field(ge=0, le=25)


class ScoreBreakdown(BaseModel):
    traction: list[BreakdownItem] = Field(default_factory=list)
    monetization: list[BreakdownItem] = Field(default_factory=list)
    outreach: list[BreakdownItem] = Field(default_factory=list)


class StartupEntry(BaseModel):
    id: str
    rank: int = 0
    rank_change: str = "NEW"
    name: str
    website: str
    niche: str
    notes: str = ""
    status: Literal["ok", "cached_retry", "unreachable"] = "ok"
    score: int = Field(ge=0, le=100)
    score_delta: int = 0
    monetization_label: str = "Public Signal Estimate"
    scores: CategoryScores
    score_breakdown: ScoreBreakdown
    signals: StartupSignals
    weekly_changes: list[str] = Field(default_factory=list)
    outreach_angle: str = ""
    enrichment_source: str = "deterministic"
    last_scraped_at: str


class MoverHighlight(BaseModel):
    id: str
    name: str
    rank: int
    rank_change: str
    score: int
    score_delta: int
    highlight: str


class LeaderboardSnapshot(BaseModel):
    generated_at: str
    snapshot_date: str
    previous_snapshot_date: str | None = None
    methodology_version: str = "1.0"
    disclaimer: str = (
        "Public Signal Estimate — scores reflect observable public web signals "
        "only and never private revenue or internal metrics."
    )
    total_startups: int
    movers: list[MoverHighlight] = Field(default_factory=list)
    startups: list[StartupEntry] = Field(default_factory=list)


class StartupSeed(BaseModel):
    id: str
    name: str
    website: str
    niche: str
    notes: str = ""


# ---------------------------------------------------------------------------
# CSV & Snapshot Loading
# ---------------------------------------------------------------------------


def load_startups_csv(csv_path: Path) -> list[StartupSeed]:
    """Load the seed list of startups from ``data/startups.csv``."""
    if not csv_path.exists():
        raise FileNotFoundError(f"Seed CSV not found at {csv_path}")

    seeds: list[StartupSeed] = []
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            row_id = (row.get("id") or "").strip()
            name = (row.get("name") or "").strip()
            website = (row.get("website") or "").strip()
            niche = (row.get("niche") or "General").strip()
            notes = (row.get("notes") or "").strip()
            if not row_id or not name or not website:
                continue
            if not website.startswith(("http://", "https://")):
                website = f"https://{website}"
            seeds.append(
                StartupSeed(
                    id=row_id,
                    name=name,
                    website=website.rstrip("/"),
                    niche=niche,
                    notes=notes,
                )
            )
    if len(seeds) > MAX_STARTUPS:
        logger.warning(
            "Seed list has %d entries; enforcing cap of %d startups.",
            len(seeds),
            MAX_STARTUPS,
        )
        return seeds[:MAX_STARTUPS]
    return seeds


def load_latest_previous_snapshot(
    snapshots_dir: Path,
    current_date: str,
) -> LeaderboardSnapshot | None:
    """Return the most recent valid snapshot strictly before ``current_date``."""
    if not snapshots_dir.exists():
        return None

    candidates: list[tuple[str, Path]] = []
    for file_path in snapshots_dir.glob("*.json"):
        stem = file_path.stem
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", stem):
            continue
        if stem < current_date:
            candidates.append((stem, file_path))

    if not candidates:
        return None

    candidates.sort(key=lambda item: item[0], reverse=True)
    _, latest_path = candidates[0]
    try:
        raw = json.loads(latest_path.read_text(encoding="utf-8"))
        return LeaderboardSnapshot.model_validate(raw)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to parse previous snapshot %s: %s", latest_path, exc)
        return None


# ---------------------------------------------------------------------------
# Polite HTTP Scraping & HTML Signal Extraction
# ---------------------------------------------------------------------------


def _is_blocked_or_empty(response: httpx.Response) -> bool:
    """Detect non-200 statuses, empty bodies, or anti-bot interstitial pages."""
    if response.status_code in (401, 403, 429) or response.status_code >= 500:
        return True
    if response.status_code >= 400:
        return True
    content_type = response.headers.get("content-type", "").lower()
    if "html" not in content_type and "text" not in content_type and content_type:
        return True
    text_lower = response.text[:4000].lower()
    if not text_lower.strip():
        return True
    return any(marker in text_lower for marker in BOT_BLOCK_MARKERS)


def _fetch_html(client: httpx.Client, url: str) -> tuple[int, str, str]:
    """Fetch a single URL safely. Returns (status_code, final_url, html_text)."""
    try:
        resp = client.get(url)
        if _is_blocked_or_empty(resp):
            return resp.status_code, str(resp.url), ""
        return resp.status_code, str(resp.url), resp.text
    except (httpx.RequestError, httpx.HTTPError) as exc:
        logger.debug("Request error fetching %s: %s", url, exc)
        return 0, url, ""


def _normalize_url(base_url: str, href: str) -> str:
    href = href.strip()
    if not href or href.startswith(("#", "javascript:", "tel:")):
        return ""
    return urljoin(base_url + "/", href)


def _extract_page_artifacts(html: str, page_url: str) -> dict[str, Any]:
    """Extract clean metadata, headings, links, and normalized text from HTML."""
    soup = BeautifulSoup(html, "html.parser")

    title = ""
    if soup.title and soup.title.string:
        title = " ".join(soup.title.string.split())

    meta_desc = ""
    desc_tag = soup.find("meta", attrs={"name": re.compile(r"^description$", re.I)})
    if desc_tag and desc_tag.get("content"):
        meta_desc = " ".join(str(desc_tag["content"]).split())
    if not meta_desc:
        og_desc = soup.find("meta", attrs={"property": "og:description"})
        if og_desc and og_desc.get("content"):
            meta_desc = " ".join(str(og_desc["content"]).split())

    h1_text = ""
    h1_tag = soup.find("h1")
    if h1_tag:
        h1_text = " ".join(h1_tag.get_text(" ", strip=True).split())

    links: list[tuple[str, str]] = []
    mailto_email = ""
    for anchor in soup.find_all("a", href=True):
        raw_href = str(anchor["href"]).strip()
        anchor_text = " ".join(anchor.get_text(" ", strip=True).split()).lower()
        if raw_href.lower().startswith("mailto:") and not mailto_email:
            candidate = raw_href[7:].split("?")[0].strip()
            if EMAIL_REGEX.fullmatch(candidate):
                mailto_email = candidate
            continue
        full_url = _normalize_url(page_url, raw_href)
        if full_url:
            links.append((full_url, anchor_text))

    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    visible_text = " ".join(soup.get_text(" ", strip=True).split())

    if not mailto_email:
        match = EMAIL_REGEX.search(visible_text[:8000])
        if match and not match.group(0).endswith((".png", ".jpg", ".svg", ".webp")):
            mailto_email = match.group(0)

    return {
        "title": title[:200],
        "meta_description": meta_desc[:360],
        "h1": h1_text[:200],
        "links": links,
        "email": mailto_email,
        "text": visible_text[:20000],
    }


def _classify_links(links: list[tuple[str, str]], base_domain: str) -> dict[str, Any]:
    """Identify social links, ATS/careers URLs, pricing, blog, and about URLs."""
    social = SocialLinks()
    discovered_paths: dict[str, str] = {}

    for full_url, anchor_text in links:
        parsed = urlparse(full_url)
        host = parsed.netloc.lower()
        path = parsed.path.lower()

        if "github.com" in host and not social.github:
            social.github = full_url
        elif ("x.com" in host or "twitter.com" in host) and not social.x:
            social.x = full_url
        elif "linkedin.com" in host and not social.linkedin:
            social.linkedin = full_url
        elif (
            "discord.gg" in host
            or "discord.com" in host
            or "slack.com" in host
            or "/discord" in path
            or "/community" in path
        ) and not social.discord_or_community:
            social.discord_or_community = full_url
        elif "producthunt.com" in host and not social.product_hunt:
            social.product_hunt = full_url

        is_same_site = base_domain in host or host == ""
        if any(
            ats in host
            for ats in ("ashbyhq.com", "greenhouse.io", "lever.co", "workable.com", "ycombinator.com/companies")
        ) and ("job" in path or "career" in path or "ashby" in host or "greenhouse" in host or "lever" in host):
            discovered_paths.setdefault("careers", full_url)

        if not is_same_site:
            continue

        if ("/pricing" in path or "pricing" == anchor_text) and "pricing" not in discovered_paths:
            discovered_paths["pricing"] = full_url
        if ("/careers" in path or "/jobs" in path or anchor_text in ("careers", "jobs", "we're hiring", "hiring")) and "careers" not in discovered_paths:
            discovered_paths["careers"] = full_url
        if ("/blog" in path or "/changelog" in path or anchor_text in ("blog", "changelog", "updates")) and "blog" not in discovered_paths:
            discovered_paths["blog"] = full_url
        if ("/about" in path or "/company" in path or "/team" in path or anchor_text in ("about", "about us", "company")) and "about" not in discovered_paths:
            discovered_paths["about"] = full_url
        if ("/contact" in path or "contact" in anchor_text) and "contact" not in discovered_paths:
            discovered_paths["contact"] = full_url

    return {"social": social, "discovered": discovered_paths}


def scrape_startup_signals(
    client: httpx.Client,
    seed: StartupSeed,
) -> tuple[Literal["ok", "failed"], StartupSignals, str]:
    """Scrape public homepage and standard paths for a startup.

    Returns (fetch_status, signals, public_text_excerpt).
    """
    status_code, final_url, home_html = _fetch_html(client, seed.website)
    if not home_html:
        logger.warning(
            "Homepage unreachable for %s (%s) [status=%s]",
            seed.name,
            seed.website,
            status_code,
        )
        return "failed", StartupSignals(), ""

    home_data = _extract_page_artifacts(home_html, final_url)
    base_domain = urlparse(final_url).netloc.lower().removeprefix("www.")
    link_info = _classify_links(home_data["links"], base_domain)
    social: SocialLinks = link_info["social"]
    discovered: dict[str, str] = link_info["discovered"]

    combined_texts = [home_data["text"]]
    contact_email = home_data["email"]
    path_hits: dict[str, str] = {}

    # Probe common public paths politely without duplicating already-checked URLs
    checked_urls: set[str] = {final_url.rstrip("/")}
    probe_targets: list[tuple[str, str]] = []
    for path in PUBLIC_PATHS:
        probe_targets.append((path.lstrip("/"), urljoin(seed.website + "/", path.lstrip("/"))))
    for key in ("pricing", "careers", "blog", "about", "contact"):
        if key in discovered:
            probe_targets.append((key, discovered[key]))

    careers_confirmed = "careers" in discovered and urlparse(discovered["careers"]).netloc != urlparse(final_url).netloc

    for label, target_url in probe_targets:
        norm = target_url.rstrip("/")
        if norm in checked_urls:
            continue
        # Skip probing /jobs if /careers already succeeded
        if label == "jobs" and careers_confirmed:
            continue
        # Only fetch same-origin pages
        if base_domain not in urlparse(target_url).netloc.lower():
            continue

        checked_urls.add(norm)
        code, resolved_url, sub_html = _fetch_html(client, target_url)
        if code == 200 and sub_html:
            sub_data = _extract_page_artifacts(sub_html, resolved_url)
            combined_texts.append(sub_data["text"])
            if not contact_email and sub_data["email"]:
                contact_email = sub_data["email"]
            sub_links = _classify_links(sub_data["links"], base_domain)
            sub_social: SocialLinks = sub_links["social"]
            if not social.github and sub_social.github:
                social.github = sub_social.github
            if not social.x and sub_social.x:
                social.x = sub_social.x
            if not social.linkedin and sub_social.linkedin:
                social.linkedin = sub_social.linkedin
            if not social.discord_or_community and sub_social.discord_or_community:
                social.discord_or_community = sub_social.discord_or_community
            if not social.product_hunt and sub_social.product_hunt:
                social.product_hunt = sub_social.product_hunt

            canonical_key = "careers" if label in ("careers", "jobs") else label
            path_hits.setdefault(canonical_key, resolved_url)
            if canonical_key == "careers":
                careers_confirmed = True

    full_text = " ".join(combined_texts)
    full_text_lower = full_text.lower()

    pricing_url = path_hits.get("pricing") or discovered.get("pricing", "")
    has_pricing = bool(pricing_url) or (
        "pricing" in full_text_lower and any(tok in full_text_lower for tok in ("/mo", "per month", "$", "free tier", "enterprise"))
    )

    tier_hits = sum(
        1
        for kw in ("free", "starter", "pro", "team", "growth", "scale", "business", "/mo", "per month")
        if kw in full_text_lower
    )
    has_multiple_tiers = tier_hits >= 3 or (has_pricing and ("$" in full_text_lower or "/mo" in full_text_lower))

    has_enterprise_plan = any(
        kw in full_text_lower
        for kw in ("enterprise", "custom pricing", "contact sales", "talk to sales", "dedicated support", "sso", "soc 2", "soc2")
    )

    checkout_cues = [
        kw
        for kw in ("get started", "start free", "free trial", "sign up", "create account", "book a demo", "stripe", "api key", "start building")
        if kw in full_text_lower
    ]
    has_self_serve_checkout = len(checkout_cues) >= 1

    careers_url = path_hits.get("careers") or discovered.get("careers", "")
    has_careers = bool(careers_url) or any(
        kw in full_text_lower for kw in ("open positions", "open roles", "we're hiring", "join our team")
    )

    blog_url = path_hits.get("blog") or discovered.get("blog", "")
    has_blog_or_changelog = bool(blog_url) or "/changelog" in full_text_lower

    about_url = path_hits.get("about") or path_hits.get("contact") or discovered.get("about") or discovered.get("contact", "")
    has_about_or_contact = bool(about_url) or bool(contact_email)

    has_founder_or_team_visibility = any(
        kw in full_text_lower
        for kw in ("founder", "co-founder", "ceo", "cto", "our team", "about us", "backed by", "y combinator")
    )

    signals = StartupSignals(
        has_pricing=has_pricing,
        pricing_url=pricing_url,
        has_multiple_tiers=has_multiple_tiers,
        has_enterprise_plan=has_enterprise_plan,
        has_self_serve_checkout=has_self_serve_checkout,
        has_careers=has_careers,
        careers_url=careers_url,
        has_blog_or_changelog=has_blog_or_changelog,
        blog_url=blog_url,
        has_about_or_contact=has_about_or_contact,
        about_url=about_url,
        has_founder_or_team_visibility=has_founder_or_team_visibility,
        social_links=social,
        contact_email=contact_email,
        meta_title=home_data["title"],
        meta_description=home_data["meta_description"],
        h1=home_data["h1"],
    )

    return "ok", signals, full_text[:3500]


# ---------------------------------------------------------------------------
# Diff Detection & Deterministic Scoring (0-100)
# ---------------------------------------------------------------------------


def detect_weekly_changes(
    current: StartupSignals,
    previous: StartupSignals | None,
) -> tuple[list[str], bool]:
    """Compare current signals against previous week's signals.

    Returns (human_readable_changes, has_meaningful_trigger).
    """
    if previous is None:
        return ["Newly added to weekly tracker"], True

    changes: list[str] = []
    if current.has_pricing and not previous.has_pricing:
        changes.append("Added pricing page")
    elif not current.has_pricing and previous.has_pricing:
        changes.append("Pricing page no longer detected")

    if current.has_careers and not previous.has_careers:
        changes.append("Hiring page detected")
    elif not current.has_careers and previous.has_careers:
        changes.append("Hiring page no longer detected")

    if current.has_blog_or_changelog and not previous.has_blog_or_changelog:
        changes.append("Blog or changelog detected")

    if current.has_enterprise_plan and not previous.has_enterprise_plan:
        changes.append("Added enterprise plan signals")

    if current.has_multiple_tiers and not previous.has_multiple_tiers:
        changes.append("Added multi-tier pricing signals")

    if current.has_self_serve_checkout and not previous.has_self_serve_checkout:
        changes.append("Added self-serve signup/checkout signals")

    if current.has_founder_or_team_visibility and not previous.has_founder_or_team_visibility:
        changes.append("Founder/team visibility detected")

    new_socials: list[str] = []
    if current.social_links.github and not previous.social_links.github:
        new_socials.append("GitHub")
    if current.social_links.x and not previous.social_links.x:
        new_socials.append("X")
    if current.social_links.linkedin and not previous.social_links.linkedin:
        new_socials.append("LinkedIn")
    if current.social_links.discord_or_community and not previous.social_links.discord_or_community:
        new_socials.append("Community")
    if current.social_links.product_hunt and not previous.social_links.product_hunt:
        new_socials.append("Product Hunt")
    if new_socials:
        changes.append(f"Added {', '.join(new_socials)} link(s)")

    has_trigger = len(changes) > 0
    if not changes:
        changes.append("No structural signal changes vs. last week")

    return changes, has_trigger


def score_startup(
    signals: StartupSignals,
    public_text: str,
    has_weekly_trigger: bool,
    is_baseline_run: bool,
) -> tuple[int, CategoryScores, ScoreBreakdown]:
    """Compute transparent deterministic score (0-100) from public signals."""
    text_lower = public_text.lower()

    # --- 1. Traction & Market Signals (40 pts) ---
    hiring_pts = 12 if signals.has_careers else 0
    hiring_item = BreakdownItem(
        criterion="Active Hiring / Careers Page",
        earned=hiring_pts,
        max=12,
        passed=hiring_pts > 0,
        detail=f"Careers signal found ({signals.careers_url or 'hiring text'})"
        if hiring_pts
        else "No /careers or /jobs page detected",
    )

    blog_pts = 0
    if signals.has_blog_or_changelog:
        blog_pts += 7
        if any(tok in text_lower for tok in ("changelog", "2026", "2025", "release", "launch")):
            blog_pts += 3
    blog_item = BreakdownItem(
        criterion="Blog / Changelog Updates",
        earned=blog_pts,
        max=10,
        passed=blog_pts > 0,
        detail=f"Updates detected ({signals.blog_url or 'changelog/release cues'})"
        if blog_pts
        else "No active /blog or changelog detected",
    )

    comm_pts = 0
    comm_parts: list[str] = []
    if signals.social_links.github:
        comm_pts += 5
        comm_parts.append("GitHub")
    if signals.social_links.discord_or_community or signals.social_links.product_hunt:
        comm_pts += 5
        comm_parts.append("Community/PH")
    comm_item = BreakdownItem(
        criterion="Community & Dev Ecosystem",
        earned=comm_pts,
        max=10,
        passed=comm_pts > 0,
        detail=f"Found {', '.join(comm_parts)}" if comm_parts else "No GitHub or community links found",
    )

    vp_pts = 0
    if len(signals.meta_title) >= 4:
        vp_pts += 2
    if len(signals.meta_description) >= 25:
        vp_pts += 3
    if len(signals.h1) >= 8:
        vp_pts += 3
    vp_item = BreakdownItem(
        criterion="Clear Value Proposition",
        earned=vp_pts,
        max=8,
        passed=vp_pts >= 5,
        detail=f"Title ({len(signals.meta_title)}c), description ({len(signals.meta_description)}c), H1 ({len(signals.h1)}c)",
    )

    traction_items = [hiring_item, blog_item, comm_item, vp_item]
    traction_score = sum(i.earned for i in traction_items)

    # --- 2. Monetization & Revenue Proxy (35 pts) ---
    pricing_pts = 15 if signals.has_pricing else 0
    pricing_item = BreakdownItem(
        criterion="Public Pricing Page",
        earned=pricing_pts,
        max=15,
        passed=pricing_pts > 0,
        detail=f"Pricing reachable ({signals.pricing_url or 'pricing section'})"
        if pricing_pts
        else "No public pricing page detected",
    )

    tier_pts = 0
    if signals.has_multiple_tiers:
        tier_pts += 5
    if signals.has_enterprise_plan:
        tier_pts += 5
    tier_item = BreakdownItem(
        criterion="Multiple Tiers & Enterprise Plan",
        earned=tier_pts,
        max=10,
        passed=tier_pts > 0,
        detail="Multi-tier and enterprise signals present"
        if tier_pts == 10
        else ("Partial tier/enterprise signals" if tier_pts else "No clear multi-tier or enterprise cues"),
    )

    checkout_cues = sum(
        1
        for kw in ("get started", "start free", "free trial", "sign up", "book a demo", "stripe", "api key", "start building")
        if kw in text_lower
    )
    checkout_pts = 10 if checkout_cues >= 2 else (5 if (checkout_cues == 1 or signals.has_self_serve_checkout) else 0)
    checkout_item = BreakdownItem(
        criterion="Self-Serve Checkout / Trial Signals",
        earned=checkout_pts,
        max=10,
        passed=checkout_pts > 0,
        detail=f"{checkout_cues} self-serve SaaS conversion signal(s) detected"
        if checkout_pts
        else "No clear self-serve signup or checkout CTA",
    )

    monetization_items = [pricing_item, tier_item, checkout_item]
    monetization_score = sum(i.earned for i in monetization_items)

    # --- 3. Outreach Readiness (25 pts) ---
    contact_pts = 0
    if signals.has_about_or_contact:
        contact_pts += 5
    if signals.contact_email or "contact" in (signals.about_url or "").lower() or "book a demo" in text_lower:
        contact_pts += 3
    contact_item = BreakdownItem(
        criterion="Accessible Contact / About Page",
        earned=contact_pts,
        max=8,
        passed=contact_pts > 0,
        detail=f"Contact/About path found ({signals.contact_email or signals.about_url or 'demo CTA'})"
        if contact_pts
        else "No public contact or about page detected",
    )

    team_pts = 6 if signals.has_founder_or_team_visibility else 0
    team_item = BreakdownItem(
        criterion="Founder / Team Visibility",
        earned=team_pts,
        max=6,
        passed=team_pts > 0,
        detail="Founder, team, or backing signals visible" if team_pts else "No founder/team visibility signals",
    )

    social_channels = sum(
        1
        for val in (signals.social_links.x, signals.social_links.linkedin, signals.social_links.github)
        if val
    )
    social_pts = min(6, social_channels * 2)
    social_item = BreakdownItem(
        criterion="Active X / LinkedIn / GitHub Links",
        earned=social_pts,
        max=6,
        passed=social_pts > 0,
        detail=f"{social_channels} of 3 primary social/dev channels linked",
    )

    if has_weekly_trigger:
        trigger_pts = 5
        trigger_detail = "Fresh weekly change or new entry trigger detected"
    elif is_baseline_run and signals.has_blog_or_changelog:
        trigger_pts = 3
        trigger_detail = "Active blog/changelog signal on baseline"
    else:
        trigger_pts = 0
        trigger_detail = "No new weekly trigger detected"
    trigger_item = BreakdownItem(
        criterion="Fresh Weekly Change Triggers",
        earned=trigger_pts,
        max=5,
        passed=trigger_pts > 0,
        detail=trigger_detail,
    )

    outreach_items = [contact_item, team_item, social_item, trigger_item]
    outreach_score = sum(i.earned for i in outreach_items)

    total = traction_score + monetization_score + outreach_score
    return (
        total,
        CategoryScores(
            traction=traction_score,
            monetization=monetization_score,
            outreach=outreach_score,
        ),
        ScoreBreakdown(
            traction=traction_items,
            monetization=monetization_items,
            outreach=outreach_items,
        ),
    )


# ---------------------------------------------------------------------------
# Outreach Angle (Deterministic + Optional Free-Tier LLM Hook)
# ---------------------------------------------------------------------------


def build_deterministic_outreach_angle(
    seed: StartupSeed,
    signals: StartupSignals,
    weekly_changes: list[str],
) -> str:
    """Create a concise, actionable outreach angle purely from public signals."""
    hooks: list[str] = []
    if signals.has_careers:
        hooks.append("active hiring momentum")
    if signals.has_enterprise_plan:
        hooks.append("upmarket enterprise expansion")
    elif signals.has_pricing and signals.has_self_serve_checkout:
        hooks.append("self-serve PLG funnel")
    if signals.has_blog_or_changelog:
        hooks.append("recent product/changelog updates")

    trigger_note = ""
    meaningful = [c for c in weekly_changes if "No structural" not in c and "Baseline" not in c]
    if meaningful:
        trigger_note = f" Timely trigger: {meaningful[0].lower()}."

    if hooks:
        return (
            f"Reach out to {seed.name} ({seed.niche}) referencing their "
            f"{' and '.join(hooks[:2])}.{trigger_note}"
        )
    return (
        f"Introduce a focused value proposition tailored to {seed.name}'s "
        f"{seed.niche} product positioning.{trigger_note}"
    )


def maybe_enrich_with_llm(
    seed: StartupSeed,
    signals: StartupSignals,
    public_text: str,
    fallback_angle: str,
) -> tuple[str, str]:
    """Optional free-tier LLM enrichment (USE_LLM=true + GEMINI_API_KEY or GROQ_API_KEY).

    Always returns (outreach_angle, source) and never raises on API failures.
    """
    use_llm = os.getenv("USE_LLM", "false").strip().lower() in ("true", "1", "yes")
    if not use_llm:
        return fallback_angle, "deterministic"

    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    groq_key = os.getenv("GROQ_API_KEY", "").strip()
    if not gemini_key and not groq_key:
        logger.info("USE_LLM=true but no GEMINI_API_KEY or GROQ_API_KEY set; using deterministic fallback.")
        return fallback_angle, "deterministic"

    prompt = (
        "You are a concise B2B startup analyst. Based ONLY on the public website "
        "summary below, return strict JSON with one key `outreach_angle` (max 28 words) "
        "suggesting a helpful, non-spammy conversation starter.\n"
        f"Startup: {seed.name} ({seed.niche})\n"
        f"Title: {signals.meta_title}\n"
        f"Description: {signals.meta_description}\n"
        f"Excerpt: {public_text[:1200]}"
    )

    try:
        with httpx.Client(timeout=10.0) as llm_client:
            if gemini_key:
                url = (
                    "https://generativelanguage.googleapis.com/v1beta/models/"
                    f"gemini-2.5-flash:generateContent?key={gemini_key}"
                )
                payload = {
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {
                        "responseMimeType": "application/json",
                        "temperature": 0.2,
                    },
                }
                resp = llm_client.post(url, json=payload)
                resp.raise_for_status()
                data = resp.json()
                raw_json = data["candidates"][0]["content"]["parts"][0]["text"]
                parsed = json.loads(raw_json)
                angle = str(parsed.get("outreach_angle", "")).strip()
                if angle:
                    return angle[:260], "gemini"

            if groq_key:
                url = "https://api.groq.com/openai/v1/chat/completions"
                headers = {"Authorization": f"Bearer {groq_key}"}
                payload = {
                    "model": "llama-3.1-8b-instant",
                    "response_format": {"type": "json_object"},
                    "temperature": 0.2,
                    "messages": [
                        {"role": "system", "content": 'Return JSON only: {"outreach_angle": "..."}'},
                        {"role": "user", "content": prompt},
                    ],
                }
                resp = llm_client.post(url, headers=headers, json=payload)
                resp.raise_for_status()
                raw_json = resp.json()["choices"][0]["message"]["content"]
                parsed = json.loads(raw_json)
                angle = str(parsed.get("outreach_angle", "")).strip()
                if angle:
                    return angle[:260], "groq"
    except Exception as exc:  # noqa: BLE001
        logger.warning("Optional LLM enrichment failed for %s (%s); using deterministic angle.", seed.name, exc)

    return fallback_angle, "deterministic"


# ---------------------------------------------------------------------------
# Pipeline Orchestration
# ---------------------------------------------------------------------------


def build_movers(entries: list[StartupEntry]) -> list[MoverHighlight]:
    """Pick up to 4 notable movers (rank climbs, NEW entries, or score jumps)."""
    scored_movers: list[tuple[int, StartupEntry]] = []
    for entry in entries:
        if entry.rank_change == "NEW":
            priority = 1000 + entry.score
        else:
            rank_num = int(entry.rank_change)
            priority = abs(rank_num) * 100 + abs(entry.score_delta) * 10
            if rank_num > 0 or entry.score_delta > 0:
                priority += 50
        if priority > 0 and (entry.rank_change != "0" or entry.score_delta != 0):
            scored_movers.append((priority, entry))

    scored_movers.sort(key=lambda item: item[0], reverse=True)
    highlights: list[MoverHighlight] = []
    for _, entry in scored_movers[:4]:
        highlight_text = entry.weekly_changes[0] if entry.weekly_changes else "Updated public signals"
        highlights.append(
            MoverHighlight(
                id=entry.id,
                name=entry.name,
                rank=entry.rank,
                rank_change=entry.rank_change,
                score=entry.score,
                score_delta=entry.score_delta,
                highlight=highlight_text,
            )
        )
    return highlights


def run_pipeline(
    csv_path: Path = DEFAULT_CSV_PATH,
    snapshots_dir: Path = DEFAULT_SNAPSHOTS_DIR,
    leaderboard_path: Path = DEFAULT_LEADERBOARD_PATH,
    snapshot_date: str | None = None,
    domain_delay: float = DOMAIN_DELAY_SECONDS,
    transport: httpx.BaseTransport | None = None,
) -> LeaderboardSnapshot:
    """Execute the full scrape -> diff -> grade -> publish pipeline."""
    now_utc = dt.datetime.now(dt.timezone.utc)
    run_date = snapshot_date or now_utc.strftime("%Y-%m-%d")
    generated_at = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

    seeds = load_startups_csv(csv_path)
    previous_snapshot = load_latest_previous_snapshot(snapshots_dir, run_date)
    prev_by_id: dict[str, StartupEntry] = (
        {item.id: item for item in previous_snapshot.startups}
        if previous_snapshot
        else {}
    )

    entries: list[StartupEntry] = []
    client_kwargs: dict[str, Any] = {
        "headers": {
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        },
        "timeout": httpx.Timeout(REQUEST_TIMEOUT_SECONDS),
        "follow_redirects": True,
    }
    if transport is not None:
        client_kwargs["transport"] = transport

    with httpx.Client(**client_kwargs) as client:
        for index, seed in enumerate(seeds):
            if index > 0 and domain_delay > 0:
                time.sleep(domain_delay)

            logger.info("[%d/%d] Inspecting %s (%s)", index + 1, len(seeds), seed.name, seed.website)
            prev_entry = prev_by_id.get(seed.id)
            fetch_status, signals, public_text = scrape_startup_signals(client, seed)

            if fetch_status == "failed":
                if prev_entry is not None:
                    logger.info("Using cached previous metrics for %s (cached_retry)", seed.name)
                    entries.append(
                        StartupEntry(
                            id=seed.id,
                            name=seed.name,
                            website=seed.website,
                            niche=seed.niche,
                            notes=seed.notes,
                            status="cached_retry",
                            score=prev_entry.score,
                            score_delta=0,
                            scores=prev_entry.scores,
                            score_breakdown=prev_entry.score_breakdown,
                            signals=prev_entry.signals,
                            weekly_changes=[
                                "Site temporarily unreachable; retained previous week's cached signals"
                            ],
                            outreach_angle=prev_entry.outreach_angle,
                            enrichment_source=prev_entry.enrichment_source,
                            last_scraped_at=prev_entry.last_scraped_at,
                        )
                    )
                    continue

                # Brand-new startup unreachable on very first crawl
                empty_signals = StartupSignals()
                zero_score, cat_scores, breakdown = score_startup(
                    empty_signals, "", has_weekly_trigger=False, is_baseline_run=True
                )
                entries.append(
                    StartupEntry(
                        id=seed.id,
                        name=seed.name,
                        website=seed.website,
                        niche=seed.niche,
                        notes=seed.notes,
                        status="unreachable",
                        score=zero_score,
                        score_delta=0,
                        scores=cat_scores,
                        score_breakdown=breakdown,
                        signals=empty_signals,
                        weekly_changes=["Site unreachable on initial crawl; will retry next week"],
                        outreach_angle=f"Verify {seed.name}'s public domain before outreach.",
                        enrichment_source="deterministic",
                        last_scraped_at=generated_at,
                    )
                )
                continue

            weekly_changes, has_trigger = detect_weekly_changes(
                signals,
                prev_entry.signals if prev_entry else None,
            )
            total_score, cat_scores, breakdown = score_startup(
                signals,
                public_text,
                has_weekly_trigger=has_trigger,
                is_baseline_run=prev_entry is None,
            )
            deterministic_angle = build_deterministic_outreach_angle(seed, signals, weekly_changes)
            outreach_angle, enrichment_source = maybe_enrich_with_llm(
                seed, signals, public_text, deterministic_angle
            )

            entries.append(
                StartupEntry(
                    id=seed.id,
                    name=seed.name,
                    website=seed.website,
                    niche=seed.niche,
                    notes=seed.notes,
                    status="ok",
                    score=total_score,
                    score_delta=(total_score - prev_entry.score) if prev_entry else 0,
                    scores=cat_scores,
                    score_breakdown=breakdown,
                    signals=signals,
                    weekly_changes=weekly_changes,
                    outreach_angle=outreach_angle,
                    enrichment_source=enrichment_source,
                    last_scraped_at=generated_at,
                )
            )

    # Sort descending by total score, then traction, then monetization, then name
    entries.sort(
        key=lambda e: (-e.score, -e.scores.traction, -e.scores.monetization, e.name.lower())
    )

    for idx, entry in enumerate(entries, start=1):
        entry.rank = idx
        prev_entry = prev_by_id.get(entry.id)
        if prev_entry is None or prev_entry.rank <= 0:
            entry.rank_change = "NEW"
        else:
            delta_rank = prev_entry.rank - entry.rank
            if delta_rank > 0:
                entry.rank_change = f"+{delta_rank}"
            elif delta_rank < 0:
                entry.rank_change = str(delta_rank)
            else:
                entry.rank_change = "0"

    movers = build_movers(entries)
    snapshot = LeaderboardSnapshot(
        generated_at=generated_at,
        snapshot_date=run_date,
        previous_snapshot_date=previous_snapshot.snapshot_date if previous_snapshot else None,
        total_startups=len(entries),
        movers=movers,
        startups=entries,
    )

    snapshots_dir.mkdir(parents=True, exist_ok=True)
    snapshot_file = snapshots_dir / f"{run_date}.json"
    snapshot_json = snapshot.model_dump_json(indent=2)
    snapshot_file.write_text(snapshot_json + "\n", encoding="utf-8")

    leaderboard_path.parent.mkdir(parents=True, exist_ok=True)
    leaderboard_path.write_text(snapshot_json + "\n", encoding="utf-8")

    logger.info("Saved snapshot to %s and leaderboard to %s", snapshot_file, leaderboard_path)
    return snapshot


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Fetch public startup signals and grade leaderboard.")
    parser.add_argument("--csv", type=Path, default=DEFAULT_CSV_PATH, help="Path to startups.csv")
    parser.add_argument("--snapshots-dir", type=Path, default=DEFAULT_SNAPSHOTS_DIR, help="Path to snapshots directory")
    parser.add_argument("--output", type=Path, default=DEFAULT_LEADERBOARD_PATH, help="Path to leaderboard.json")
    parser.add_argument("--date", type=str, default=None, help="Override snapshot date (YYYY-MM-DD)")
    parser.add_argument("--delay", type=float, default=DOMAIN_DELAY_SECONDS, help="Seconds delay between domains")
    return parser.parse_args()


if __name__ == "__main__":
    cli_args = parse_args()
    run_pipeline(
        csv_path=cli_args.csv,
        snapshots_dir=cli_args.snapshots_dir,
        leaderboard_path=cli_args.output,
        snapshot_date=cli_args.date,
        domain_delay=cli_args.delay,
    )
