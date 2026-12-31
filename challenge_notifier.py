"""Monitor challenge.gov.bd for newly published competitions and send email alerts.

Usage:
    python challenge_notifier.py              # Check and email on new challenges
    python challenge_notifier.py --dry-run    # Check and print results without emailing
    python challenge_notifier.py --test-email # Send a test email to verify SMTP settings

Required environment variables (unless using --dry-run):
    SMTP_USER      Gmail address (or SMTP username)
    SMTP_PASSWORD  Gmail App Password (16 characters, not your normal password)
    NOTIFY_EMAIL   Recipient email address (defaults to SMTP_USER if omitted)

Optional environment variables:
    SMTP_HOST      SMTP server host (default: smtp.gmail.com)
    SMTP_PORT      SMTP server port (default: 587)
    STATE_FILE     Path to JSON state file (default: seen_challenges.json)
    NOTIFY_ON_FIRST_RUN  Set to "true" to email existing challenges on first run
"""

from __future__ import annotations

import argparse
import html
import json
import logging
import os
import re
import smtplib
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Iterable
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://challenge.gov.bd"
SEED_URLS = (
    f"{BASE_URL}/",
    f"{BASE_URL}/en/challenges",
    f"{BASE_URL}/bn/challenges",
)

CHALLENGE_PATH_RE = re.compile(r"^/(?:(?:en|bn)/)?challenges/([^/?#]+)/?$", re.IGNORECASE)
IGNORED_SLUGS = {"", "all", "archive", "closed", "open", "submit", "new", "index"}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; ChallengeGovBdNotifier/1.0; +https://challenge.gov.bd/)"
    ),
    "Accept-Language": "en-US,en;q=0.9,bn;q=0.8",
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Challenge:
    slug: str
    title: str
    url: str
    summary: str = ""
    first_seen: str = ""


def fetch_html(url: str, timeout: int = 20) -> str | None:
    """Fetch raw HTML from a URL, returning None on network/HTTP errors."""
    try:
        resp = requests.get(url, headers=HEADERS, timeout=timeout)
        resp.raise_for_status()
        return resp.text
    except requests.RequestException as exc:
        logger.warning("Could not fetch %s: %s", url, exc)
        return None


def clean_text(text: str, max_len: int = 240) -> str:
    """Normalize whitespace and truncate cleanly."""
    normalized = " ".join(text.split())
    if len(normalized) <= max_len:
        return normalized
    return normalized[: max_len - 1].rstrip() + "…"


def extract_challenges_from_html(page_html: str, page_url: str) -> dict[str, Challenge]:
    """Extract unique challenge entries keyed by normalized slug."""
    soup = BeautifulSoup(page_html, "html.parser")
    found: dict[str, Challenge] = {}
    now_iso = datetime.now(timezone.utc).isoformat()

    for anchor in soup.find_all("a", href=True):
        href = anchor["href"].strip()
        abs_url = urljoin(page_url, href)
        parsed = urlparse(abs_url)

        if parsed.netloc and "challenge.gov.bd" not in parsed.netloc.lower():
            continue

        match = CHALLENGE_PATH_RE.match(parsed.path)
        if not match:
            continue

        slug = match.group(1).lower()
        if slug in IGNORED_SLUGS:
            continue

        # Prefer canonical /en/challenges/<slug> or preserve original path
        canonical_url = f"{BASE_URL}{parsed.path.rstrip('/')}"

        # Try to pull a meaningful title from nearby card/heading or anchor text
        title = ""
        summary = ""
        card = anchor.find_parent(["article", "section", "li", "div"])
        if card:
            heading = card.find(["h1", "h2", "h3", "h4"])
            if heading:
                title = clean_text(heading.get_text(" "), max_len=140)
            para = card.find("p")
            if para:
                summary = clean_text(para.get_text(" "), max_len=240)

        if not title:
            anchor_text = clean_text(anchor.get_text(" "), max_len=140)
            if anchor_text and anchor_text.lower() not in {
                "view details",
                "submit",
                "apply",
                "learn more",
                "read more",
                "details",
            }:
                title = anchor_text
            else:
                title = slug.replace("-", " ").replace("_", " ").title()

        existing = found.get(slug)
        # Keep the richer record if the same slug appears multiple times on a page
        if existing is None or (len(title) > len(existing.title) and "view details" not in title.lower()):
            found[slug] = Challenge(
                slug=slug,
                title=title,
                url=canonical_url,
                summary=summary or (existing.summary if existing else ""),
                first_seen=now_iso,
            )

    return found


def enrich_challenge_details(challenge: Challenge) -> Challenge:
    """Fetch the challenge detail page to fill in title/summary if sparse."""
    if challenge.summary and challenge.title != challenge.slug.replace("-", " ").title():
        return challenge

    detail_html = fetch_html(challenge.url)
    if not detail_html:
        return challenge

    soup = BeautifulSoup(detail_html, "html.parser")
    title = challenge.title
    summary = challenge.summary

    h1 = soup.find("h1")
    if h1:
        candidate = clean_text(h1.get_text(" "), max_len=140)
        if candidate:
            title = candidate
    elif soup.title and soup.title.string:
        title = clean_text(soup.title.string.split("|")[0], max_len=140)

    if not summary:
        meta_desc = soup.find("meta", attrs={"name": "description"})
        if meta_desc and meta_desc.get("content"):
            summary = clean_text(meta_desc["content"], max_len=240)
        else:
            p = soup.find("p")
            if p:
                summary = clean_text(p.get_text(" "), max_len=240)

    return Challenge(
        slug=challenge.slug,
        title=title,
        url=challenge.url,
        summary=summary,
        first_seen=challenge.first_seen,
    )


def scrape_all_challenges() -> dict[str, Challenge]:
    """Scan all seed URLs on challenge.gov.bd and return discovered challenges."""
    discovered: dict[str, Challenge] = {}
    any_fetched = False

    for url in SEED_URLS:
        logger.info("Fetching %s", url)
        page_html = fetch_html(url)
        if page_html is None:
            continue
        any_fetched = True
        found = extract_challenges_from_html(page_html, url)
        for slug, item in found.items():
            if slug not in discovered:
                discovered[slug] = item

    if not any_fetched:
        raise RuntimeError("Failed to fetch any challenge.gov.bd pages.")

    return {slug: enrich_challenge_details(item) for slug, item in discovered.items()}


def load_seen(state_file: Path) -> dict[str, dict]:
    """Load previously seen challenges from JSON state file."""
    if not state_file.exists():
        return {}
    try:
        return json.loads(state_file.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("Could not read state file %s (%s); starting fresh.", state_file, exc)
        return {}


def save_seen(state_file: Path, seen: dict[str, dict]) -> None:
    """Persist seen challenges cleanly."""
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(
        json.dumps(seen, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def build_email_message(
    challenges: Iterable[Challenge],
    sender: str,
    recipient: str,
    is_test: bool = False,
) -> EmailMessage:
    """Build a multipart plain-text + HTML notification email."""
    items = list(challenges)
    count = len(items)

    if is_test:
        subject = "[Test] challenge.gov.bd notifier is working"
    elif count == 1:
        subject = f"New challenge on challenge.gov.bd: {items[0].title}"
    else:
        subject = f"{count} new challenges published on challenge.gov.bd"

    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = recipient
    msg["Subject"] = subject

    if is_test:
        plain = (
            "Your challenge.gov.bd email notifier is configured correctly.\n"
            f"Checked at: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}\n"
        )
        html_body = (
            "<p>Your <strong>challenge.gov.bd</strong> email notifier is configured correctly.</p>"
            f"<p style='color:#555;font-size:13px;'>Checked at: "
            f"{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}</p>"
        )
    else:
        plain_lines = [
            f"{count} new competition(s) found on challenge.gov.bd:\n",
        ]
        html_cards = []
        for c in items:
            plain_lines.append(f"- {c.title}\n  {c.url}")
            if c.summary:
                plain_lines.append(f"  {c.summary}")
            plain_lines.append("")

            summary_html = (
                f"<p style='margin:6px 0 0;color:#444;font-size:14px;'>{html.escape(c.summary)}</p>"
                if c.summary
                else ""
            )
            html_cards.append(
                "<div style='border:1px solid #e2e8f0;border-radius:8px;padding:14px 16px;"
                "margin-bottom:12px;background:#ffffff;'>"
                f"<a href='{html.escape(c.url)}' style='font-size:16px;font-weight:600;"
                f"color:#0f5132;text-decoration:none;'>{html.escape(c.title)}</a>"
                f"{summary_html}"
                f"<p style='margin:8px 0 0;font-size:12px;'>"
                f"<a href='{html.escape(c.url)}' style='color:#2563eb;'>View challenge →</a>"
                "</p></div>"
            )

        plain = "\n".join(plain_lines)
        html_body = (
            "<div style='font-family:system-ui,-apple-system,sans-serif;max-width:600px;'>"
            f"<h2 style='margin:0 0 14px;font-size:18px;color:#111;'>"
            f"New challenge(s) on challenge.gov.bd</h2>"
            + "".join(html_cards)
            + "<p style='color:#64748b;font-size:12px;margin-top:16px;'>"
            "Sent automatically by your challenge.gov.bd monitor.</p></div>"
        )

    msg.set_content(plain)
    msg.add_alternative(html_body, subtype="html")
    return msg


def send_email(msg: EmailMessage) -> None:
    """Send an EmailMessage using SMTP with STARTTLS."""
    host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
    port = int(os.environ.get("SMTP_PORT", "587"))
    user = os.environ.get("SMTP_USER", "").strip()
    password = os.environ.get("SMTP_PASSWORD", "").strip()

    if not user or not password:
        raise RuntimeError("SMTP_USER and SMTP_PASSWORD environment variables are required.")

    with smtplib.SMTP(host, port, timeout=30) as server:
        server.ehlo()
        server.starttls()
        server.ehlo()
        server.login(user, password)
        server.send_message(msg)
    logger.info("Email sent to %s", msg["To"])


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Check challenge.gov.bd for new competitions and send SMTP email alerts."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Scrape and print discovered/new challenges without sending email or updating state.",
    )
    parser.add_argument(
        "--test-email",
        action="store_true",
        help="Send a test email to verify your SMTP configuration and exit.",
    )
    args = parser.parse_args()

    sender = os.environ.get("SMTP_USER", "").strip()
    recipient = os.environ.get("NOTIFY_EMAIL", sender).strip()
    state_file = Path(os.environ.get("STATE_FILE", "seen_challenges.json"))
    notify_first = os.environ.get("NOTIFY_ON_FIRST_RUN", "false").lower() == "true"

    if args.test_email:
        if not sender or not recipient:
            logger.error("Set SMTP_USER and NOTIFY_EMAIL before running --test-email.")
            return 1
        msg = build_email_message([], sender=sender, recipient=recipient, is_test=True)
        send_email(msg)
        return 0

    try:
        current = scrape_all_challenges()
    except RuntimeError as exc:
        logger.error("%s", exc)
        return 1

    logger.info("Discovered %d challenge(s) on challenge.gov.bd.", len(current))
    if not current:
        logger.info(
            "No challenge links matched static HTML. If the site switched to client-side JS, "
            "switch fetch_html() to a headless browser such as Playwright."
        )
        return 0

    seen = load_seen(state_file)
    is_first_run = len(seen) == 0
    new_items = [item for slug, item in current.items() if slug not in seen]

    if args.dry_run:
        logger.info("[DRY RUN] %d new challenge(s) would trigger alerts:", len(new_items))
        for item in new_items:
            print(f"  • {item.title}\n    {item.url}")
            if item.summary:
                print(f"    {item.summary}")
        return 0

    if new_items and (not is_first_run or notify_first):
        if not sender or not recipient:
            logger.error("Set SMTP_USER, SMTP_PASSWORD, and NOTIFY_EMAIL to send alerts.")
            return 1
        msg = build_email_message(new_items, sender=sender, recipient=recipient)
        send_email(msg)
    elif is_first_run:
        logger.info(
            "First run: saved %d baseline challenge(s) without emailing "
            "(set NOTIFY_ON_FIRST_RUN=true to email them).",
            len(new_items),
        )
    else:
        logger.info("No new challenges since last check.")

    for slug, item in current.items():
        if slug not in seen:
            seen[slug] = asdict(item)
    save_seen(state_file, seen)
    return 0


if __name__ == "__main__":
    sys.exit(main())