import os
import re
import sqlite3
import time
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

WEBHOOK_URL = os.getenv("PROMO_WEBHOOK_URL", "").strip()
DB_PATH = "./data/promo.db"
MIN_HOURLY_EUR = 15.0  # If an hourly rate is explicitly listed, drop anything below this

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
}

URLS = [
    ("jobs-stadt", "https://www.promotionbasis.de/jobs-stadt/muenchen"),
    ("promotionjobs", "https://www.promotionbasis.de/promotionjobs/muenchen"),
    ("studentenjobs", "https://www.promotionbasis.de/studentenjobs/muenchen"),
]

# 1. Must be tech-relevant
TECH_KEYWORDS = (
    "technik", "elektronik", "electronics", "hardware", "notebook", "laptop",
    "tablet", "android", "samsung", "lenovo", "apple", "asus", "hp", "dell",
    "microsoft", "computer", "gaming", "smartphone", "consumer", "tech",
    "mediamarkt", "saturn", "cyberport", "audio", "smart home", "tv",
    "kamera", "it-",
)

# 2. Must be Werkstudent or Teilzeit (or explicit student/weekend shift)
SCHEDULE_KEYWORDS = (
    "werkstudent", "teilzeit", "studentenjob", "nebenjob", "minijob",
    "samstag", "wochenende", "part-time", "working student",
)

# 3. Drop Vollzeit-only postings (unless they also mention Werkstudent/Teilzeit)
FULLTIME_KEYWORDS = ("vollzeit", "full-time", "festanstellung")

# 4. Noise / unrelated excludes
EXCLUDE_KEYWORDS = (
    "kinder in not", "schenke kindern", "spenden", "fundraising",
    "vape", "tabak", "zigarette", "beauty", "parfüm", "douglas", "kosmetik",
    "bali", "casting", "komparse", "flyer", "gastronomie", "aufbauhelfer",
    "callcenter", "photovoltaik", "wärmepumpe", "schlafsysteme",
)

HOURLY_RE = re.compile(r"(\d{2}(?:[.,]\d{1,2})?)\s*€\s*(?:/|pro)?\s*(?:h|std|stunde)", re.I)


def init_db() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS seen_promos (
            url TEXT PRIMARY KEY,
            title TEXT,
            source TEXT,
            first_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.commit()
    return conn


def extract_hourly_rate(text: str) -> float | None:
    m = HOURLY_RE.search(text)
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", "."))
    except ValueError:
        return None


def classify_listing(title: str, context: str = "") -> tuple[bool, str, list[str], float | None]:
    blob = f"{title} {context}".lower()

    if any(bad in blob for bad in EXCLUDE_KEYWORDS):
        return False, "drop (excluded)", [], None

    tech_hits = [kw for kw in TECH_KEYWORDS if kw in blob]
    if not tech_hits:
        return False, "drop (not tech)", [], None

    has_schedule = any(kw in blob for kw in SCHEDULE_KEYWORDS)
    is_fulltime_only = any(kw in blob for kw in FULLTIME_KEYWORDS) and not has_schedule
    if is_fulltime_only or not has_schedule:
        return False, "drop (not werkstudent/teilzeit)", tech_hits, None

    rate = extract_hourly_rate(blob)
    if rate is not None and rate < MIN_HOURLY_EUR:
        return False, f"drop (pay {rate:.2f}€/h < {MIN_HOURLY_EUR:.0f}€)", tech_hits, rate

    tier = "werkstudent" if "werkstudent" in blob else "teilzeit"
    return True, tier, tech_hits, rate


def send_discord(
    source: str, title: str, link: str, tier: str, hits: list[str], rate: float | None
) -> None:
    if not WEBHOOK_URL:
        print(f"[DRY RUN] [{tier.upper()}] {rate or '?'}€/h | {title} | {hits} | {link}")
        return

    color = 0x2ECC71 if tier == "werkstudent" else 0x3498DB
    pay_text = f"**{rate:.2f} €/h**" if rate is not None else "Not listed"
    payload = {
        "embeds": [
            {
                "title": title[:256],
                "url": link,
                "color": color,
                "fields": [
                    {"name": "Type", "value": tier.capitalize(), "inline": True},
                    {"name": "Pay", "value": pay_text, "inline": True},
                    {"name": "Source", "value": f"`promotionbasis/{source}`", "inline": True},
                    {"name": "Tech Match", "value": f"`{', '.join(hits)}`", "inline": False},
                ],
            }
        ]
    }
    resp = requests.post(WEBHOOK_URL, json=payload, timeout=15)
    resp.raise_for_status()


def fetch_listings(source: str, page_url: str) -> list[tuple[str, str, str, str]]:
    found = []
    try:
        r = requests.get(page_url, headers=HEADERS, timeout=20)
        r.raise_for_status()
        soup = BeautifulSoup(r.content, "html.parser")

        for a in soup.find_all("a", href=True):
            href = a["href"]
            if "/job/" not in href and "/jobs/" not in href:
                continue
            title = " ".join(a.get_text(" ", strip=True).split())
            if len(title) < 8 or title.lower() in ("details", "jetzt bewerben"):
                continue
            # Grab surrounding card text so we catch "Werkstudent", "Teilzeit", and "€/h"
            card = a.find_parent(["article", "li", "div"])
            context = " ".join(card.get_text(" ", strip=True).split())[:500] if card else ""
            full_url = urljoin("https://www.promotionbasis.de", href).split("?")[0]
            found.append((source, title, full_url, context))
    except Exception as e:
        print(f"[{source}] Fetch error: {e}")

    seen_local = set()
    unique = []
    for item in found:
        if item[2] not in seen_local:
            seen_local.add(item[2])
            unique.append(item)
    return unique


def run_once(conn: sqlite3.Connection) -> None:
    new_count = 0
    dropped_count = 0
    for source, url in URLS:
        listings = fetch_listings(source, url)
        print(f"[{source}] Fetched {len(listings)} candidate links")
        for src, title, link, context in listings:
            row = conn.execute(
                "SELECT 1 FROM seen_promos WHERE url = ?", (link,)
            ).fetchone()
            if row:
                continue

            keep, tier, hits, rate = classify_listing(title, context)
            conn.execute(
                "INSERT INTO seen_promos (url, title, source) VALUES (?, ?, ?)",
                (link, title, src),
            )
            conn.commit()

            if not keep:
                dropped_count += 1
                continue

            try:
                send_discord(src, title, link, tier, hits, rate)
                new_count += 1
                time.sleep(0.8)
            except Exception as e:
                print(f"[discord] Error sending {link}: {e}")
    print(f"Done. Sent {new_count} filtered promo listings (dropped {dropped_count}).")


if __name__ == "__main__":
    run_once(init_db())
