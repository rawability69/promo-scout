import json
import os
import re
import time
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://www.promotionbasis.de"
LIST_URL = "https://www.promotionbasis.de/studentenjobs/muenchen"
WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
SEEN_FILE = Path("/app/data/seen.json")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
}

# Checked ONLY against the job title + URL (prevents sidebar/similar-job false positives)
TITLE_EXCLUDE_TERMS = [
    "vertriebspartner",
    "casting",
    "dating-abenteuer",
    "tv-show",
    "reality-tv",
    "statisten",
    "spendensammler",
    "spendenwerber",
    "fundraiser",
    "fundraising",
    "dialoger",
    "door to door",
    "door-to-door",
    "haustür",
    "haustuer",
    "kontoboost",
    "schenke kindern hoffnung",
]

# Strict phrases only (checked in main description)
BODY_EXCLUDE_TERMS = [
    "gewerbeschein erforderlich",
    "nur mit gewerbeschein",
    "gewerbeschein notwendig",
    "gewerbeschein vorausgesetzt",
    "auf gewerbeschein",
    "eigener gewerbeschein",
    "nur auf rechnung",
    "reine provision",
]

PREFER_TERMS = [
    "ohne gewerbeschein",
    "kein gewerbeschein",
    "brand ambassador",
    "markenbotschafter",
    "sales promoter",
    "fachberater",
    "promoter",
    "technik",
    "elektro",
    "retail",
    "werkstudent",
    "studentenjob",
    "studentische aushilfe",
    "minijob",
    "556",
    "538",
    "kurzfristige beschäftigung",
    "kurzfristige beschaeftigung",
    "lohnsteuer",
    "sozialversicherung",
    "festanstellung",
    "anstellung",
    "messe",
    "hostess",
    "host ",
]

MUNICH_PATTERN = re.compile(r"\b(münchen|muenchen|munich|plz 8|80\d{3}|81\d{3}|85\d{3})\b", re.IGNORECASE)

def load_seen() -> set[str]:
    if SEEN_FILE.exists():
        try:
            return set(json.loads(SEEN_FILE.read_text(encoding="utf-8")))
        except Exception:
            return set()
    return set()

def save_seen(seen: set[str]) -> None:
    SEEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    SEEN_FILE.write_text(json.dumps(sorted(seen), indent=2), encoding="utf-8")

def send_discord(title: str, url: str, reason: str) -> None:
    if not WEBHOOK_URL:
        print(f"[DRY RUN] {title} | {url} | {reason}")
        return
    payload = {
        "content": (
            f"**Munich Student Job**\n"
            f"**{title}**\n"
            f"{reason}\n"
            f"{url}"
        )
    }
    resp = requests.post(WEBHOOK_URL, json=payload, timeout=15)
    resp.raise_for_status()

def check_job_detail(title: str, url: str) -> tuple[bool, str]:
    title_url = f"{title} {url}".lower()

    # 1. Fast title/URL spam filter
    for bad in TITLE_EXCLUDE_TERMS:
        if bad in title_url:
            return False, f"Skipped title/URL (matched '{bad}')"

    # 2. Fast Munich check on card text first
    if not MUNICH_PATTERN.search(title_url):
        return False, "Skipped (not Munich / PLZ 8 in listing card)"

    try:
        r = requests.get(url, headers=HEADERS, timeout=15)
        r.raise_for_status()
        r.encoding = "utf-8"
    except Exception as e:
        return True, f"Could not inspect details ({e}) — check manually"

    soup = BeautifulSoup(r.text, "html.parser")
    for tag in soup(["nav", "header", "footer", "script", "style", "aside"]):
        tag.decompose()

    main = soup.find("main") or soup.find("article") or soup
    body_text = main.get_text(" ", strip=True).lower()

    # 3. Strict Gewerbeschein phrase check on body
    for bad in BODY_EXCLUDE_TERMS:
        if bad in body_text:
            return False, f"Skipped body (matched '{bad}')"

    combined = f"{title_url} {body_text}"
    matched = [g.strip() for g in PREFER_TERMS if g in combined]
    if matched:
        return True, "Matches: " + ", ".join(dict.fromkeys(matched[:5]))

    return True, "Munich location verified, no Gewerbeschein/spam keywords found"

def main() -> None:
    seen = load_seen()
    r = requests.get(LIST_URL, headers=HEADERS, timeout=20)
    r.raise_for_status()
    r.encoding = "utf-8"

    soup = BeautifulSoup(r.text, "html.parser")
    job_links = {}

    for a in soup.find_all("a", href=True):
        href = a["href"]
        if "/jobs/" in href and re.search(r"-\d+$", href):
            full_url = urljoin(BASE_URL, href.split("?")[0])
            title = " ".join(a.get_text(" ", strip=True).split())
            if title and full_url not in job_links:
                job_links[full_url] = title

    print(f"Found {len(job_links)} job links on page.")
    sent = 0
    for url, title in job_links.items():
        if url in seen:
            continue
        keep, reason = check_job_detail(title, url)
        print(f"NEW: {title} -> {keep} ({reason})")
        if keep:
            send_discord(title, url, reason)
            sent += 1
            time.sleep(1.5)
        seen.add(url)
        time.sleep(1.0)

    save_seen(seen)
    print(f"Done. Sent {sent} alert(s).")

if __name__ == "__main__":
    main()
