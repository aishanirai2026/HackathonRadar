import base64
from concurrent.futures import ThreadPoolExecutor
import json
import pandas as pd
from pipeline import (
    HackathonEvent,
    classify_eligibility_and_normalize,
    deduplicate_events,
    fetch_from_source,
    generate_ics,
    rank_event,
    verify_link_and_freshness,
)
import streamlit as st

st.set_page_config(page_title="Hackathon Radar", layout="wide")


def add_bg_from_local(image_file):
  with open(image_file, "rb") as file:
    encoded_string = base64.b64encode(file.read()).decode()

  st.markdown(
      f"""
        <style>
        .stApp {{
            background-image: linear-gradient(rgba(255, 255, 255, 0.85), rgba(255, 255, 255, 0.85)), 
                              url("data:image/jpeg;base64,{encoded_string}");
            background-size: cover;
            background-position: center;
            background-repeat: no-repeat;
            background-attachment: fixed;
        }}
        
        [data-testid="stSidebar"] {{
            background-color: rgba(240, 242, 246, 0.85);
        }}
        </style>
        """,
      unsafe_allow_html=True,
  )


# Replace this with your exact WhatsApp image filename (e.g. "cat_bg.jpeg")
# <--- Paste this block right between st.set_page_config and st.title
def add_bg_from_local(image_file):
  with open(image_file, "rb") as file:
    encoded_string = base64.b64encode(file.read()).decode()

  st.markdown(
      f"""
        <style>
        .stApp, [data-testid="stAppViewContainer"] {{
            background-image: linear-gradient(rgba(255, 255, 255, 0.80), rgba(255, 255, 255, 0.80)), 
                              url("data:image/jpeg;base64,{encoded_string}");
            background-size: cover;
            background-position: center;
            background-repeat: no-repeat;
            background-attachment: fixed;
        }}

        [data-testid="stHeader"], .main .block-container {{
            background-color: transparent !important;
        }}

        [data-testid="stSidebar"] {{
            background-color: rgba(240, 242, 246, 0.80) !important;
        }}
        </style>
        """,
      unsafe_allow_html=True,
  )


add_bg_from_local("cat_bg.jpeg.jpeg")

st.title("Hackathon Radar")
st.caption("Live event discovery, deduplication, ...")
  
import streamlit as st
from concurrent.futures import ThreadPoolExecutor, as_completed
from pipeline import (
    fetch_from_source,
    classify_eligibility_and_normalize,
    verify_link_and_freshness,
    deduplicate_events,
    rank_event,
    generate_ics,
    HackathonEvent,
)

st.set_page_config(page_title="Hackathon Radar", layout="wide")
st.title("Hackathon Radar")
st.caption("Live event discovery, deduplication, eligibility reasoning, and verification")

# Sidebar: Student Profile & Preferences (Page 11 Inputs)
with st.sidebar:
    st.header("1. Student Profile")
    institution = st.text_input("Institution", "VIT Vellore")
    year = st.selectbox("Year of Study", ["1st Year", "2nd Year", "3rd Year", "4th Year"], index=1)
    team_size = st.number_input("Team Size", min_value=1, max_value=6, value=4)

    st.header("2. Preferences")
    interests_raw = st.text_input("Interests (comma-separated)", "AI, Machine Learning, Web3")
    mode_filter = st.multiselect("Mode", ["Online", "Hybrid", "On-site"], default=["Online", "Hybrid", "On-site"])
    time_window = st.slider("Time Window (Days)", 15, 90, 60)

# 6 Sources (Devfolio, Unstop, Luma + 3 college/community sites per FR-3.1)
SOURCES = {
    "Devfolio": "https://devfolio.co",
    "Unstop": "https://unstop.com",
   # "Luma": "https://lu.ma",
   # "MLH": "https://mlh.io",
   # "HackerEarth": "https://hackerearth.com",
   # "Devpost": "https://devpost.com",
}

if st.button("Scan Live Hackathons", type="primary"):
    profile = {
        "institution": institution,
        "year": year,
        "team_size": team_size,
        "time_window_days": time_window,
    }
    interests = [i.strip().lower() for i in interests_raw.split(",") if i.strip()]

    raw_items = []
    failed_sources = []
    status_box = st.status("Running TinyFish agents across 6 sources...", expanded=True)

    # Run sources concurrently
    with ThreadPoolExecutor(max_workers=1) as executor:
        future_to_src = {executor.submit(fetch_from_source, name, url): name for name, url in SOURCES.items()}
        for future in as_completed(future_to_src):
            src_name = future_to_src[future]
            res = future.result()
            if res:
                status_box.write(f"✅ **{src_name}**: Found {len(res)} listings")
                raw_items.extend(res)
            else:
                status_box.write(f"⚠️ **{src_name}**: No listings returned or timed out")
                failed_sources.append(src_name)

    status_box.write("🧠 Classifying eligibility & verifying live registration links...")
    processed_events = []
    for item in raw_items:
        try:
            enriched = classify_eligibility_and_normalize(item, profile)
            ev = HackathonEvent(**enriched)
            ev = verify_link_and_freshness(ev)
            if ev.status != "closed" and ev.mode in mode_filter:
                ev.match_score = rank_event(ev, interests)
                processed_events.append(ev)
        except Exception:
            continue

    final_events = sorted(deduplicate_events(processed_events), key=lambda x: x.match_score, reverse=True)
    st.session_state["events"] = final_events
    st.session_state["failed_sources"] = failed_sources
    status_box.update(label="Scan complete!", state="complete", expanded=False)

if "events" in st.session_state:
    events = st.session_state["events"]
    if st.session_state.get("failed_sources"):
        st.warning(f"Partial source failure (handled gracefully): {', '.join(st.session_state['failed_sources'])}")

    if not events:
        st.info("No open hackathons matched your filters. Try expanding your mode or time window.")
    else:
        st.success(f"Showing {len(events)} verified, deduplicated upcoming events.")

        # Export Buttons (FR-3.7)
        c1, c2, c3 = st.columns(3)
        json_data = json.dumps([e.model_dump() for e in events], indent=2)
        df = pd.DataFrame([e.model_dump() for e in events])

        c1.download_button("Download JSON", json_data, "hackathon_radar.json", "application/json")
        c2.download_button("Download CSV", df.to_csv(index=False), "hackathon_radar.csv", "text/csv")
        c3.download_button("Download Calendar (.ics)", generate_ics(events), "hackathon_radar.ics", "text/calendar")

        st.divider()

        # Render Event Cards
        for ev in events:
            with st.container(border=True):
                left, right = st.columns([4, 1])
                left.subheader(f"{ev.event_name} — `{ev.mode}`")
                left.caption(
                    f"**Organiser:** {ev.organiser} | **Dates:** {ev.start_date} to {ev.end_date} | "
                    f"**Deadline:** {ev.registration_deadline} | **Prize:** {ev.prize_pool}"
                )
                left.write(f"**Eligibility:** `{ev.eligibility_label.upper()}` — {ev.eligibility_reason}")
                left.write(f"**Themes:** {', '.join(ev.themes) if ev.themes else 'General'} | **Sources:** {', '.join(ev.sources)} | **Link Status:** `{ev.status}`")
                right.metric("Match Score", f"{ev.match_score}/100")
                right.link_button("Register Now", ev.registration_url)
