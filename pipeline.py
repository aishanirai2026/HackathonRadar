import time
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
import os
import json
import requests
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from typing import List
from pydantic import BaseModel
from rapidfuzz import fuzz
from icalendar import Calendar, Event
from dotenv import load_dotenv
from google import genai

load_dotenv()

TINYFISH_API_KEY = os.getenv("TINYFISH_API_KEY", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")

# Verify exact TinyFish endpoint in your console's API docs if needed
TINYFISH_AGENT_URL = "https://agent.tinyfish.ai/v1/automation/run"
IST = timezone(timedelta(hours=5, minutes=30))

# Exact Output Schema from Page 12 of the PDF
class HackathonEvent(BaseModel):
    event_name: str
    organiser: str = "Not stated"
    type: str = "Hackathon"
    start_date: str
    end_date: str
    registration_deadline: str = "Not stated"
    mode: str = "Online"
    venue: str = "Not stated"
    region: str = "India"
    eligibility_text: str = "Not stated"
    eligibility_label: str = "unclear"   # eligible | likely eligible | not eligible | unclear
    eligibility_reason: str = "Not enough details provided."
    team_size: str = "Not stated"
    fee: str = "Not stated"
    prize_pool: str = "Not stated"
    themes: List[str] = []
    event_url: str
    registration_url: str
    sources: List[str]
    retrieved_at: str
    status: str = "open"
    match_score: int = 0


def classify_eligibility_and_normalize(raw_item: dict, profile: dict) -> dict:
    """Uses Gemini to classify eligibility strictly without guessing (FR-3.3)."""
    if not GEMINI_API_KEY:
        raw_item["eligibility_label"] = "unclear"
        raw_item["eligibility_reason"] = "LLM API key not configured; marked unclear."
        return raw_item

    client = genai.Client(api_key=GEMINI_API_KEY)
    prompt = f"""
    Analyze this hackathon against the student profile and return ONLY a valid JSON object.
    
    Student Profile: {json.dumps(profile)}
    Hackathon Data: {json.dumps(raw_item)}
    
    Rules:
    1. Set 'eligibility_label' to strictly one of: "eligible", "likely eligible", "not eligible", or "unclear".
       If eligibility_text is missing or vague, you MUST choose "unclear" (never guess).
    2. Set 'eligibility_reason' to a single concise sentence explaining the label.
    3. Normalize 'start_date', 'end_date', and 'registration_deadline' to ISO YYYY-MM-DD (or "Not stated").
    4. Normalize 'mode' to strictly one of: "Online", "Hybrid", or "On-site".
    5. Extract 'themes' as a list of short topic tags (e.g., ["AI", "Web3"]).
    
    Return JSON with keys: eligibility_label, eligibility_reason, start_date, end_date, registration_deadline, mode, themes.
    """
    try:
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
            config={"response_mime_type": "application/json"}
        )
        parsed = json.loads(response.text)
        raw_item.update(parsed)
    except Exception:
        raw_item["eligibility_label"] = "unclear"
        raw_item["eligibility_reason"] = "Could not verify eligibility automatically."
    return raw_item


def fetch_from_source(source_name: str, url: str) -> list:
    """Calls TinyFish Agent to collect upcoming hackathons from a single source."""
    headers = {
        "X-API-Key": TINYFISH_API_KEY,
        "Authorization": f"Bearer {TINYFISH_API_KEY}",
        "Content-Type": "application/json"
    }
    goal = (
        f"Find at least 5 upcoming hackathons or tech competitions on {source_name}. "
        "Return a JSON array of objects. Each object must have: "
        "event_name, organiser, type, start_date, end_date, registration_deadline, "
        "mode, venue, region, eligibility_text, team_size, fee, prize_pool, "
        "themes (list of strings), event_url, and registration_url."
    )
    payload = {"url": url, "goal": goal}
    try:
        res = requests.post(TINYFISH_AGENT_URL, json=payload, headers=headers, timeout=180)
        res.raise_for_status()
        data = res.json()

        # Handle different possible TinyFish JSON response wrappers
        items = data.get("result", data.get("data", data))
        if isinstance(items, str):
            items = json.loads(items)
        if isinstance(items, dict) and "hackathons" in items:
            items = items["hackathons"]
        if not isinstance(items, list):
            return []

        now_ist = datetime.now(IST).isoformat()
        for item in items:
            item["sources"] = [source_name]
            item["retrieved_at"] = now_ist
            if not item.get("registration_url"):
                item["registration_url"] = item.get("event_url", url)
            if not item.get("event_url"):
                item["event_url"] = url
        return items
    except Exception as e:
        print(f"[{source_name}] Fetch error: {e}")
        return []


def verify_link_and_freshness(ev: HackathonEvent) -> HackathonEvent:
    """Checks registration URL live status and filters out expired events (FR-3.4, FR-3.6)."""
    today_ist = datetime.now(IST).strftime("%Y-%m-%d")
    if ev.end_date != "Not stated" and len(ev.end_date) == 10 and ev.end_date < today_ist:
        ev.status = "closed"
        return ev

    try:
        r = requests.head(ev.registration_url, allow_redirects=True, timeout=8)
        if r.status_code >= 400:
            r = requests.get(ev.registration_url, allow_redirects=True, timeout=8)
        ev.status = "open" if r.status_code < 400 else "unverified"
    except Exception:
        ev.status = "unverified"
    return ev


def deduplicate_events(events: List[HackathonEvent]) -> List[HackathonEvent]:
    """Merges cross-posted events while keeping all source links (FR-3.2)."""
    unique: List[HackathonEvent] = []
    for ev in events:
        merged = False
        for existing in unique:
            sim = fuzz.token_sort_ratio(ev.event_name.lower(), existing.event_name.lower())
            if sim > 82 and ev.start_date == existing.start_date:
                existing.sources = list(set(existing.sources + ev.sources))
                merged = True
                break
        if not merged:
            unique.append(ev)
    return unique


def rank_event(ev: HackathonEvent, interests: List[str]) -> int:
    """Calculates match score based on eligibility, themes, and deadline urgency."""
    score = 0
    if ev.eligibility_label == "eligible":
        score += 45
    elif ev.eligibility_label == "likely eligible":
        score += 30
    elif ev.eligibility_label == "unclear":
        score += 15

    ev_themes = [t.lower() for t in ev.themes]
    matches = sum(1 for i in interests if any(i in t or t in i for t in ev_themes))
    score += min(40, matches * 20)

    if ev.status == "open":
        score += 15
    return min(100, score)


def generate_ics(events: List[HackathonEvent]) -> bytes:
    """Generates an iCalendar (.ics) file for calendar export (FR-3.7)."""
    cal = Calendar()
    cal.add("prodid", "-//Hackathon Radar//VIT Vellore//EN")
    cal.add("version", "2.0")
    for ev in events:
        try:
            event = Event()
            event.add("summary", f"{ev.event_name} ({ev.mode})")
            event.add("dtstart", datetime.fromisoformat(ev.start_date).date())
            end_dt = ev.end_date if ev.end_date != "Not stated" else ev.start_date
            event.add("dtend", datetime.fromisoformat(end_dt).date())
            event.add("description", f"Eligibility: {ev.eligibility_label}\nLink: {ev.registration_url}")
            cal.add_component(event)
        except Exception:
            continue
    return cal.to_ical()
