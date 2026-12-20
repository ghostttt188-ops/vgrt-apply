import csv
import io
import json
import os
import re
import sqlite3
import time
import urllib.request
import uuid
from collections import Counter
from datetime import datetime
from functools import wraps
from flask import (
    Flask,
    Response,
    flash,
    redirect,
    render_template_string,
    request,
    send_from_directory,
    session,
    url_for,
)
from werkzeug.utils import secure_filename

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "vgrt-ops-secret-key-2026")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "vortex2026")
DB_PATH = os.environ.get("DB_PATH", "vgrt_apps.db")
UPLOAD_DIR = os.environ.get("UPLOAD_DIR", "uploads")
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
ALLOWED_EXTS = {".pdf", ".png", ".jpg", ".jpeg", ".webp"}
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES

BASE_COVERAGE_STATES = {"AL", "FL", "MS", "TN", "IN", "OK", "AR", "GA", "OH"}

ROLES = [
    (
        "Chaser",
        "Mobile field deployment into target corridors to capture ground-truth storm reports, live video feeds, and visual confirmation of severe hazards.",
    ),
    (
        "Radar Operations",
        "Real-time dual-pol radar interrogation (reflectivity, velocity, CC, ZDR), SPC mesoanalysis, and storm-relative tracking during active events.",
    ),
    (
        "Communications Unit",
        "Relay critical warnings, field unit positioning, spotter reports, and multi-channel coordination between field teams, command, and local alerts.",
    ),
    (
        "Search and Recovery Unit",
        "Post-storm community assistance, debris clearance coordination, welfare checks, and rapid ground support alongside local emergency guidelines.",
    ),
    (
        "Logging Division",
        "Maintain structured mission logs, storm reports, damage documentation, timestamps, and post-event operational records across all active states.",
    ),
]

DIVISION_CHECKLISTS = {
    "Chaser": [
        "Reliable vehicle with all-weather tires and full tank protocol before dispatch",
        "Continuous mobile data / hotspot / Starlink connectivity in rural corridors",
        "Dashcam or stabilized live-streaming camera mount",
        "First-aid kit, flashlight, weather radio, and emergency roadside gear",
        "Strict adherence to state lighting laws and safe escape-route positioning",
    ],
    "Radar Operations": [
        "Dual-pol radar client (RadarScope Pro, GRLevel3/GR2Analyst, or equivalent)",
        "Ability to read Base Velocity, Storm-Relative Velocity (SRV), CC, and ZDR",
        "Familiarity with NWS Storm Prediction Center (SPC) mesoanalysis & outlooks",
        "Reliable dual-screen or desktop/laptop setup for multi-hour warning coverage",
        "Clear, concise verbal or text callout discipline under rapid storm evolution",
    ],
    "Communications Unit": [
        "Push-to-talk / team voice channel readiness (Zello, Discord, or radio relay)",
        "Ability to cross-check NWS county warnings and local emergency management feeds",
        "Fast, accurate relay of field spotter coordinates and hazard timestamps",
        "Backup power / battery bank for extended severe-weather watch windows",
        "Calm, structured radio/net discipline without unnecessary chatter",
    ],
    "Search and Recovery Unit": [
        "Heavy work gloves, high-visibility vest, eye protection, and sturdy boots",
        "First-aid / trauma kit and basic debris-clearing hand tools",
        "Commitment to staging only when cleared by local emergency authorities",
        "Offline GPS / mapping capability when cell towers are degraded",
        "Physical readiness for post-storm welfare checks and supply support",
    ],
    "Logging Division": [
        "Accurate UTC/local timestamping and county/state location formatting",
        "Spreadsheet or structured database entry comfort during active events",
        "Ability to catalog damage photos, hail sizes, wind reports, and radar notes",
        "Attention to detail for post-event after-action reviews and public summaries",
        "Consistent availability during or immediately following severe outbreaks",
    ],
}

VETTING_SCENARIOS = [
    {
        "id": "q1",
        "prompt": "Scenario 1 (Dual-Pol Radar): Within a tight rotational couplet on Storm-Relative Velocity, Correlation Coefficient (CC) suddenly drops below 0.80 collocated with high reflectivity. What does this most strongly indicate?",
        "options": [
            ("A", "Routine stratiform light rain"),
            ("B", "A Tornadic Debris Signature (TDS) — debris lofted by a tornado"),
            ("C", "Radar antenna calibration mode"),
        ],
        "answer": "B",
    },
    {
        "id": "q2",
        "prompt": "Scenario 2 (Field & Comms): A Chaser spots a rain-wrapped funnel cloud crossing a county highway near dusk. What is the first priority before broadcasting or relocating?",
        "options": [
            ("A", "Verify safe south/east escape route, log exact highway/county marker, and relay clear hazard details"),
            ("B", "Drive directly underneath the circulation for close-up video"),
            ("C", "Turn on unauthorized red/blue strobe lights to clear traffic"),
        ],
        "answer": "A",
    },
    {
        "id": "q3",
        "prompt": "Scenario 3 (Search & Recovery): Arriving in a neighborhood right after a damaging squall line, you see snapped utility poles with downed wires across the road. What is the proper protocol?",
        "options": [
            ("A", "Move the wires aside with wooden branches so vehicles can pass"),
            ("B", "Treat every downed line as energized, establish a safe perimeter, log coordinates, and notify utility/911 dispatch"),
            ("C", "Drive slowly over the cables to reach houses faster"),
        ],
        "answer": "B",
    },
]

US_STATES = [
    ("AL", "Alabama"), ("AK", "Alaska"), ("AZ", "Arizona"), ("AR", "Arkansas"),
    ("CA", "California"), ("CO", "Colorado"), ("CT", "Connecticut"), ("DE", "Delaware"),
    ("FL", "Florida"), ("GA", "Georgia"), ("HI", "Hawaii"), ("ID", "Idaho"),
    ("IL", "Illinois"), ("IN", "Indiana"), ("IA", "Iowa"), ("KS", "Kansas"),
    ("KY", "Kentucky"), ("LA", "Louisiana"), ("ME", "Maine"), ("MD", "Maryland"),
    ("MA", "Massachusetts"), ("MI", "Michigan"), ("MN", "Minnesota"), ("MS", "Mississippi"),
    ("MO", "Missouri"), ("MT", "Montana"), ("NE", "Nebraska"), ("NV", "Nevada"),
    ("NH", "New Hampshire"), ("NJ", "New Jersey"), ("NM", "New Mexico"), ("NY", "New York"),
    ("NC", "North Carolina"), ("ND", "North Dakota"), ("OH", "Ohio"), ("OK", "Oklahoma"),
    ("OR", "Oregon"), ("PA", "Pennsylvania"), ("RI", "Rhode Island"), ("SC", "South Carolina"),
    ("SD", "South Dakota"), ("TN", "Tennessee"), ("TX", "Texas"), ("UT", "Utah"),
    ("VT", "Vermont"), ("VA", "Virginia"), ("WA", "Washington"), ("WV", "West Virginia"),
    ("WI", "Wisconsin"), ("WY", "Wyoming"),
]

VALID_ROLES = {name for name, _ in ROLES}
VALID_STATES = {code for code, _ in US_STATES}
VALID_STATUSES = {"Pending", "Approved", "Declined", "Archived"}

_NWS_CACHE = {"ts": 0.0, "items": []}


def get_nws_ticker_items():
    now = time.time()
    if now - _NWS_CACHE["ts"] < 120 and _NWS_CACHE["items"]:
        return _NWS_CACHE["items"]

    target_events = {
        "Tornado Warning",
        "Severe Thunderstorm Warning",
        "Flash Flood Warning",
        "Extreme Wind Warning",
        "Tornado Watch",
        "Severe Thunderstorm Watch",
    }
    url = "https://api.weather.gov/alerts/active?status=actual&message_type=alert"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "(VortexGhostRadarTeam-Recruitment, contact@vortexghost.site)",
            "Accept": "application/geo+json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=4) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        items = []
        for feat in data.get("features", []):
            props = feat.get("properties", {})
            event = props.get("event", "")
            if event in target_events:
                area = props.get("areaDesc", "US Sector")
                if len(area) > 64:
                    area = area[:61] + "..."
                items.append(f"{event.upper()} — {area}")
            if len(items) >= 14:
                break
        if not items:
            items = ["NWS FEED ACTIVE — NO ACTIVE TORNADO OR SEVERE THUNDERSTORM WARNINGS NATIONWIDE"]
        _NWS_CACHE["ts"] = now
        _NWS_CACHE["items"] = items
        return items
    except Exception:
        return _NWS_CACHE["items"] or [
            "NWS LIVE FEED STANDBY — VGRT MULTI-STATE SEVERE WEATHER MONITORING ACTIVE"
        ]


def format_ref_code(app_id: int) -> str:
    return f"VGRT-{app_id:05d}"


def parse_ref_code(raw: str):
    cleaned = raw.strip().upper()
    m = re.fullmatch(r"(?:VGRT-)?0*(\d+)", cleaned)
    if not m:
        return None
    return int(m.group(1))


def get_db():
    db_dir = os.path.dirname(os.path.abspath(DB_PATH))
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def get_upload_dir() -> str:
    path = os.path.abspath(UPLOAD_DIR)
    os.makedirs(path, exist_ok=True)
    return path


def init_db():
    with get_db() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS applications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                full_name TEXT NOT NULL,
                handle TEXT NOT NULL,
                email TEXT NOT NULL,
                phone TEXT NOT NULL,
                state TEXT NOT NULL,
                role TEXT NOT NULL,
                certifications TEXT,
                vehicle_gear TEXT,
                checklist_items TEXT,
                vetting_score INTEGER NOT NULL DEFAULT 0,
                vetting_total INTEGER NOT NULL DEFAULT 3,
                cert_file TEXT,
                cert_original_name TEXT,
                experience TEXT NOT NULL,
                safety_ack INTEGER NOT NULL DEFAULT 0,
                accuracy_ack INTEGER NOT NULL DEFAULT 0,
                status TEXT DEFAULT 'Pending',
                submitted_at TEXT NOT NULL
            )
            """
        )
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(applications)").fetchall()}
        migrations = [
            ("checklist_items", "ALTER TABLE applications ADD COLUMN checklist_items TEXT"),
            ("vetting_score", "ALTER TABLE applications ADD COLUMN vetting_score INTEGER NOT NULL DEFAULT 0"),
            ("vetting_total", "ALTER TABLE applications ADD COLUMN vetting_total INTEGER NOT NULL DEFAULT 3"),
            ("cert_file", "ALTER TABLE applications ADD COLUMN cert_file TEXT"),
            ("cert_original_name", "ALTER TABLE applications ADD COLUMN cert_original_name TEXT"),
            ("safety_ack", "ALTER TABLE applications ADD COLUMN safety_ack INTEGER NOT NULL DEFAULT 0"),
            ("accuracy_ack", "ALTER TABLE applications ADD COLUMN accuracy_ack INTEGER NOT NULL DEFAULT 0"),
        ]
        for col_name, sql in migrations:
            if col_name not in cols:
                conn.execute(sql)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS partnerships (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                org_name TEXT NOT NULL,
                contact_name TEXT NOT NULL,
                email TEXT NOT NULL,
                phone TEXT NOT NULL,
                state TEXT NOT NULL,
                partner_type TEXT NOT NULL,
                coverage_area TEXT,
                website_or_handle TEXT,
                proposal TEXT NOT NULL,
                status TEXT DEFAULT 'Pending',
                submitted_at TEXT NOT NULL
            )
            """
        )
        conn.commit()


def is_persistent_db_path() -> bool:
    abs_path = os.path.abspath(DB_PATH)
    return abs_path.startswith("/var/data/") or os.environ.get("PERSISTENT_STORAGE") == "1"


def get_active_coverage_states():
    active = set(BASE_COVERAGE_STATES)
    with get_db() as conn:
        rows = conn.execute("SELECT DISTINCT state FROM applications WHERE status = 'Approved'").fetchall()
    for r in rows:
        if r["state"] in VALID_STATES:
            active.add(r["state"])
    return active


def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("is_admin"):
            return redirect(url_for("admin_login"))
        return f(*args, **kwargs)

    return decorated


BASE_STYLE = """
<style>
  :root {
    --bg: #0b0e14;
    --panel: #121722;
    --panel-alt: #181f2e;
    --border: #263044;
    --text: #e6edf7;
    --muted: #8b9bb4;
    --accent: #f59e0b;
    --accent-hover: #d97706;
    --danger: #ef4444;
    --success: #10b981;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.6;
  }
  a { color: var(--accent); text-decoration: none; }
  .container { max-width: 1160px; margin: 0 auto; padding: 0 20px; }
  .nws-ticker {
    background: #1a0d0d;
    border-bottom: 1px solid rgba(239, 68, 68, 0.45);
    color: #fecaca;
    font-size: 0.8rem;
    padding: 7px 0;
    overflow: hidden;
    white-space: nowrap;
  }
  .nws-ticker-inner {
    display: inline-block;
    padding-left: 100%;
    animation: tickerScroll 42s linear infinite;
  }
  .nws-ticker:hover .nws-ticker-inner { animation-play-state: paused; }
  .nws-pill {
    background: #ef4444;
    color: #fff;
    font-weight: 800;
    padding: 2px 7px;
    border-radius: 3px;
    margin-right: 10px;
    font-size: 0.72rem;
    letter-spacing: 0.04em;
  }
  @keyframes tickerScroll {
    0% { transform: translateX(0); }
    100% { transform: translateX(-100%); }
  }
  header {
    background: #080a0f;
    border-bottom: 1px solid var(--border);
    padding: 16px 0;
    position: sticky;
    top: 0;
    z-index: 50;
  }
  .nav {
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 12px;
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 12px;
    font-weight: 800;
    letter-spacing: 0.06em;
    font-size: 1.05rem;
    text-transform: uppercase;
  }
  .badge-live {
    background: rgba(245, 158, 11, 0.15);
    color: var(--accent);
    border: 1px solid rgba(245, 158, 11, 0.4);
    font-size: 0.72rem;
    padding: 3px 8px;
    border-radius: 4px;
    font-weight: 700;
  }
  .hero {
    padding: 48px 0 38px;
    border-bottom: 1px solid var(--border);
    background: radial-gradient(circle at top right, rgba(245, 158, 11, 0.08), transparent 55%);
  }
  .hero h1 {
    font-size: clamp(1.9rem, 4vw, 2.75rem);
    line-height: 1.15;
    margin-bottom: 14px;
    letter-spacing: -0.02em;
  }
  .hero p { color: var(--muted); max-width: 720px; font-size: 1.05rem; margin-bottom: 24px; }
  .stats-row {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
    gap: 14px;
    margin-top: 28px;
  }
  .stat-card {
    background: var(--panel);
    border: 1px solid var(--border);
    padding: 16px;
    border-radius: 8px;
  }
  .stat-card strong { display: block; font-size: 1.25rem; color: var(--accent); }
  .stat-card span { font-size: 0.85rem; color: var(--muted); }
  section { padding: 38px 0; }
  h2 {
    font-size: 1.45rem;
    margin-bottom: 18px;
    border-left: 4px solid var(--accent);
    padding-left: 12px;
  }
  .roles-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(290px, 1fr));
    gap: 16px;
  }
  .role-card {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 20px;
  }
  .role-card h3 {
    font-size: 1.08rem;
    margin-bottom: 8px;
    color: #fff;
    display: flex;
    align-items: center;
    justify-content: space-between;
  }
  .role-tag {
    font-size: 0.7rem;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--accent);
    background: rgba(245, 158, 11, 0.12);
    padding: 2px 7px;
    border-radius: 4px;
  }
  .role-card p { font-size: 0.92rem; color: var(--muted); }
  .form-box {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 28px;
  }
  .sub-panel {
    background: var(--panel-alt);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 18px;
    margin-bottom: 18px;
  }
  .sub-panel h3 {
    font-size: 1rem;
    margin-bottom: 10px;
    color: var(--accent);
  }
  .onboard-box {
    margin-top: 20px;
    padding: 20px;
    border-radius: 8px;
    background: rgba(16, 185, 129, 0.12);
    border: 1.5px solid rgba(16, 185, 129, 0.55);
  }
  .onboard-banner {
    font-size: 1.05rem;
    font-weight: 800;
    letter-spacing: 0.04em;
    color: #6ee7b7;
    margin-bottom: 6px;
  }
  .grid-2 {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
    gap: 16px;
  }
  .field { margin-bottom: 16px; }
  label {
    display: block;
    font-size: 0.85rem;
    font-weight: 600;
    margin-bottom: 6px;
    color: #cbd5e1;
  }
  .check-row {
    display: flex;
    gap: 10px;
    align-items: flex-start;
    margin-bottom: 10px;
    font-size: 0.9rem;
    color: #cbd5e1;
  }
  .check-row input[type="checkbox"],
  .check-row input[type="radio"] {
    width: auto;
    margin-top: 4px;
    flex: 0 0 auto;
  }
  .scenario-card {
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 14px;
    margin-bottom: 12px;
  }
  .scenario-card p { font-size: 0.92rem; font-weight: 600; margin-bottom: 8px; color: #f1f5f9; }
  input, select, textarea {
    width: 100%;
    background: var(--bg);
    border: 1px solid var(--border);
    color: var(--text);
    padding: 11px 12px;
    border-radius: 6px;
    font-size: 0.95rem;
    font-family: inherit;
  }
  input:focus, select:focus, textarea:focus { outline: none; border-color: var(--accent); }
  .btn {
    display: inline-block;
    background: var(--accent);
    color: #0b0e14;
    font-weight: 700;
    border: none;
    padding: 11px 20px;
    border-radius: 6px;
    cursor: pointer;
    font-size: 0.92rem;
    transition: background 0.15s;
  }
  .btn:hover { background: var(--accent-hover); }
  .btn-sm { padding: 6px 11px; font-size: 0.78rem; }
  .btn-outline {
    background: transparent;
    border: 1px solid var(--border);
    color: var(--text);
  }
  .btn-outline:hover { border-color: var(--accent); color: var(--accent); background: transparent; }
  .btn-danger { background: var(--danger); color: #fff; }
  .alert {
    padding: 14px 18px;
    border-radius: 6px;
    margin-bottom: 20px;
    font-weight: 600;
    background: rgba(16, 185, 129, 0.14);
    border: 1px solid rgba(16, 185, 129, 0.4);
    color: #6ee7b7;
  }
  .alert-error {
    background: rgba(239, 68, 68, 0.14);
    border-color: rgba(239, 68, 68, 0.4);
    color: #fca5a5;
  }
  .alert-warn {
    background: rgba(245, 158, 11, 0.14);
    border-color: rgba(245, 158, 11, 0.45);
    color: #fcd34d;
  }
  .toolbar {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 12px;
    flex-wrap: wrap;
    margin-bottom: 18px;
  }
  .filter-bar { display: flex; gap: 7px; flex-wrap: wrap; }
  .state-map {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(68px, 1fr));
    gap: 8px;
  }
  .state-tile {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 8px 6px;
    text-align: center;
    color: var(--muted);
    font-size: 0.76rem;
  }
  .state-tile.active {
    border-color: var(--success);
    background: rgba(16, 185, 129, 0.14);
    color: #ecfdf5;
  }
  .state-tile.admin-active {
    border-color: var(--accent);
    background: rgba(245, 158, 11, 0.14);
    color: var(--text);
  }
  .state-tile strong { display: block; font-size: 0.92rem; }
  .table-wrap { overflow-x: auto; }
  table {
    width: 100%;
    border-collapse: collapse;
    background: var(--panel);
    border: 1px solid var(--border);
    font-size: 0.87rem;
  }
  th, td {
    padding: 11px 13px;
    text-align: left;
    border-bottom: 1px solid var(--border);
    vertical-align: top;
  }
  th { background: var(--panel-alt); color: var(--muted); font-weight: 700; text-transform: uppercase; font-size: 0.75rem; }
  .status-pill {
    display: inline-block;
    padding: 3px 8px;
    border-radius: 4px;
    font-size: 0.75rem;
    font-weight: 700;
  }
  .st-Pending { background: rgba(245, 158, 11, 0.18); color: #fbbf24; }
  .st-Approved { background: rgba(16, 185, 129, 0.18); color: #34d399; }
  .st-Declined { background: rgba(239, 68, 68, 0.18); color: #f87171; }
  .st-Archived { background: rgba(148, 163, 184, 0.2); color: #cbd5e1; }
  .hp-field { position: absolute; left: -9999px; opacity: 0; height: 0; }
  footer {
    border-top: 1px solid var(--border);
    padding: 28px 0;
    color: var(--muted);
    font-size: 0.85rem;
    text-align: center;
  }
</style>
"""

INDEX_HTML = """
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Join Vortex Ghost Radar Team (VGRT)</title>
  {{ base_style|safe }}
</head>
<body>
  <div class="nws-ticker" role="region" aria-label="Live NWS Alerts">
    <div class="nws-ticker-inner">
      <span class="nws-pill">LIVE NWS ALERTS</span>
      {{ ticker_items | join('  &bull;  ') }}
    </div>
  </div>

  <header>
    <div class="container nav">
      <div class="brand">
        <span>VORTEX GHOST RADAR TEAM</span>
        <span class="badge-live">RECRUITING OPEN</span>
      </div>
      <div>
        <a href="{{ url_for('partners_portal') }}" class="btn btn-sm btn-outline">Partnerships</a>
        <a href="{{ url_for('status_lookup') }}" class="btn btn-sm btn-outline" style="margin-left:6px;">Check Status &amp; Pass</a>
        <a href="#apply" class="btn btn-sm" style="margin-left:6px;">Apply Now</a>
        <a href="{{ url_for('admin_dashboard') }}" class="btn btn-sm btn-outline" style="margin-left:6px;">Command Login</a>
      </div>
    </div>
  </header>

  <div class="hero">
    <div class="container">
      <h1>Severe Weather Field Ops, Radar &amp; Response Divisions</h1>
      <p>
        Vortex Ghost Radar Team (VGRT) &amp; Sylacauga Weather 24 (SYL24) operate across active severe weather corridors with nationwide recruitment across all 50 US states. Review our divisions, complete the readiness checklist and 3-scenario check, and print your Provisional Pass upon submission.
      </p>
      <a href="#apply" class="btn">Submit Team Application</a>

      <div class="stats-row">
        <div class="stat-card">
          <strong>{{ active_states|length }} Active States</strong>
          <span>AL, FL, MS, TN, IN, OK, AR, GA, OH + expanding nationwide</span>
        </div>
        <div class="stat-card">
          <strong>5 Divisions</strong>
          <span>Chaser, Radar, Comms, Search &amp; Recovery, Logging</span>
        </div>
        <div class="stat-card">
          <strong>Provisional Pass</strong>
          <span>Instant printable Cadet / Applicant ID upon apply</span>
        </div>
      </div>
    </div>
  </div>

  <section>
    <div class="container">
      <h2>Active Coverage Map (50 States)</h2>
      <p style="color:var(--muted); font-size:0.92rem; margin-bottom:14px;">
        Green states mark current VGRT operational coverage (<strong style="color:#6ee7b7;">{{ active_states|length }} active</strong>). All 50 states are open for new applicants.
      </p>
      <div class="state-map">
        {% for code, name in states %}
          {% set is_cov = code in active_states %}
          <div class="state-tile {{ 'active' if is_cov else '' }}" title="{{ name }}">
            <strong>{{ code }}</strong>
            <span>{{ 'Active' if is_cov else 'Open' }}</span>
          </div>
        {% endfor %}
      </div>
    </div>
  </section>

  <section style="padding-top:10px;">
    <div class="container">
      <h2>Operational Divisions</h2>
      <div class="roles-grid">
        {% for role_name, role_desc in roles %}
        <div class="role-card">
          <h3>
            <span>{{ role_name }}</span>
            <span class="role-tag">Recruiting</span>
          </h3>
          <p>{{ role_desc }}</p>
        </div>
        {% endfor %}
      </div>
    </div>
  </section>

  <section id="apply">
    <div class="container">
      <h2>VGRT Personnel Application</h2>
      {% with messages = get_flashed_messages(with_categories=true) %}
        {% for category, message in messages %}
          <div class="alert {{ 'alert-error' if category == 'error' else '' }}">{{ message }}</div>
        {% endfor %}
      {% endwith %}

      {% if last_ref_code %}
        <div class="alert" style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px;">
          <span>Reference ID <strong>{{ last_ref_code }}</strong> is active. Print or save your Provisional Pass now:</span>
          <a href="{{ url_for('provisional_pass', ref_code=last_ref_code) }}" class="btn btn-sm">Open Printable Provisional Pass</a>
        </div>
      {% endif %}

      <div class="form-box">
        <form method="POST" action="{{ url_for('submit_application') }}" enctype="multipart/form-data">
          <div class="hp-field" aria-hidden="true">
            <label for="website_hp">Leave blank</label>
            <input id="website_hp" type="text" name="website_hp" tabindex="-1" autocomplete="off">
          </div>

          <div class="grid-2">
            <div class="field">
              <label>Full Name *</label>
              <input type="text" name="full_name" required placeholder="e.g. Jordan Miller">
            </div>
            <div class="field">
              <label>Social Handle / Callsign *</label>
              <input type="text" name="handle" required placeholder="e.g. @BamaStormWx or Spotter ID">
            </div>
          </div>

          <div class="grid-2">
            <div class="field">
              <label>Email Address *</label>
              <input type="email" name="email" required placeholder="you@example.com">
            </div>
            <div class="field">
              <label>Phone Number (SMS/Call) *</label>
              <input type="tel" name="phone" required placeholder="(256) 555-0194">
            </div>
          </div>

          <div class="grid-2">
            <div class="field">
              <label>Home State (All 50 US States) *</label>
              <select name="state" required>
                <option value="">Select your state...</option>
                {% for code, name in states %}
                <option value="{{ code }}">{{ name }} ({{ code }})</option>
                {% endfor %}
              </select>
            </div>
            <div class="field">
              <label>Division Applying For *</label>
              <select id="role-select" name="role" required onchange="renderChecklist()">
                <option value="">Select a division...</option>
                {% for role_name, _ in roles %}
                <option value="{{ role_name }}">{{ role_name }}</option>
                {% endfor %}
              </select>
            </div>
          </div>

          <div id="checklist-panel" class="sub-panel" style="display:none;">
            <h3 id="checklist-title">Division Readiness Checklist</h3>
            <p style="font-size:0.84rem; color:var(--muted); margin-bottom:10px;">
              Check the items you already have ready for this division:
            </p>
            <div id="checklist-items"></div>
          </div>

          <div class="grid-2">
            <div class="field">
              <label>Certifications (SKYWARN, CERT, FEMA IS-100, Ham Radio)</label>
              <input type="text" name="certifications" placeholder="e.g. NWS SKYWARN, CERT, FEMA IS-100.C">
            </div>
            <div class="field">
              <label>Cert / ID Proof Upload (PDF, PNG, JPG, WEBP — max 5 MB)</label>
              <input type="file" name="cert_file" accept=".pdf,.png,.jpg,.jpeg,.webp">
            </div>
          </div>

          <div class="field">
            <label>Vehicle, Comms, Radar or Field Equipment</label>
            <input type="text" name="vehicle_gear" placeholder="e.g. AWD Vehicle, Starlink, RadarScope Pro, Amber/White LEDs">
          </div>

          <div class="field">
            <label>Relevant Experience &amp; Availability *</label>
            <textarea name="experience" rows="4" required placeholder="Describe your storm chasing, radar analysis, communications, search & recovery, or logging background, plus your typical availability..."></textarea>
          </div>

          <div class="sub-panel">
            <h3>3-Scenario Vetting Challenge *</h3>
            <p style="font-size:0.84rem; color:var(--muted); margin-bottom:12px;">
              Answer all three operational scenarios below. Your score is recorded with your application for VGRT Command review.
            </p>
            {% for sc in scenarios %}
              <div class="scenario-card">
                <p>{{ sc['prompt'] }}</p>
                {% for opt_key, opt_label in sc['options'] %}
                  <label class="check-row" style="margin-bottom:6px;">
                    <input type="radio" name="{{ sc['id'] }}" value="{{ opt_key }}" required>
                    <span><strong>{{ opt_key }}.</strong> {{ opt_label }}</span>
                  </label>
                {% endfor %}
              </div>
            {% endfor %}
          </div>

          <div class="field">
            <label class="check-row">
              <input type="checkbox" name="safety_ack" value="1" required>
              <span>I agree to obey all traffic laws, NWS/SKYWARN safety guidelines, and local emergency directives, and I will never conduct reckless intercepts or unauthorized emergency lighting use. *</span>
            </label>
            <label class="check-row">
              <input type="checkbox" name="accuracy_ack" value="1" required>
              <span>I confirm that my application details, certifications, and field/recovery reports are accurate and understand VGRT Command may archive or remove inactive or inaccurate entries. *</span>
            </label>
          </div>

          <button type="submit" class="btn">Submit Application &amp; Generate Provisional Pass</button>
        </form>
      </div>
    </div>
  </section>

  <footer>
    <div class="container">
      &copy; 2026 Vortex Ghost Radar Team (VGRT) &bull; Sylacauga Weather 24 (SYL24)
    </div>
  </footer>

  <script>
    const CHECKLISTS = {{ checklists_json|safe }};
    function renderChecklist() {
      const role = document.getElementById("role-select").value;
      const panel = document.getElementById("checklist-panel");
      const title = document.getElementById("checklist-title");
      const container = document.getElementById("checklist-items");
      container.innerHTML = "";
      if (!role || !CHECKLISTS[role]) {
        panel.style.display = "none";
        return;
      }
      title.textContent = role + " — Readiness Checklist";
      CHECKLISTS[role].forEach((item) => {
        const label = document.createElement("label");
        label.className = "check-row";
        const cb = document.createElement("input");
        cb.type = "checkbox";
        cb.name = "readiness_items";
        cb.value = item;
        const span = document.createElement("span");
        span.textContent = item;
        label.appendChild(cb);
        label.appendChild(span);
        container.appendChild(label);
      });
      panel.style.display = "block";
    }
  </script>
</body>
</html>
"""

STATUS_HTML = """
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>VGRT Application Status &amp; Onboarding</title>
  {{ base_style|safe }}
</head>
<body>
  <header>
    <div class="container nav">
      <div class="brand">VGRT STATUS &amp; ONBOARDING</div>
      <div>
        <a href="{{ url_for('index') }}" class="btn btn-sm btn-outline">Application Form</a>
        <a href="{{ url_for('admin_dashboard') }}" class="btn btn-sm btn-outline" style="margin-left:6px;">Command Login</a>
      </div>
    </div>
  </header>

  <section>
    <div class="container" style="max-width:680px;">
      <h2>Check Application Status</h2>
      <p style="color:var(--muted); margin-bottom:18px;">
        Enter your application reference code (for example <code>VGRT-00001</code>) and the email address used on your submission to view your review status or print your Provisional Pass.
      </p>

      {% with messages = get_flashed_messages(with_categories=true) %}
        {% for category, message in messages %}
          <div class="alert {{ 'alert-error' if category == 'error' else '' }}">{{ message }}</div>
        {% endfor %}
      {% endwith %}

      <div class="form-box">
        <form method="POST">
          <div class="grid-2">
            <div class="field">
              <label>Reference Code *</label>
              <input type="text" name="ref_code" value="{{ ref_code }}" required placeholder="VGRT-00001">
            </div>
            <div class="field">
              <label>Email Address *</label>
              <input type="email" name="email" value="{{ email }}" required placeholder="you@example.com">
            </div>
          </div>
          <button type="submit" class="btn">Lookup Status</button>
        </form>

        {% if record %}
          <div style="margin-top:22px; padding-top:18px; border-top:1px solid var(--border);">
            <div style="display:flex; justify-content:space-between; align-items:center; gap:10px; flex-wrap:wrap;">
              <strong>{{ ref_code }} &bull; {{ record['full_name'] }} ({{ record['role'] }})</strong>
              <span class="status-pill st-{{ record['status'] }}">{{ record['status'] }}</span>
            </div>
            <p style="color:var(--muted); font-size:0.9rem; margin:8px 0 14px;">
              State: <strong>{{ record['state'] }}</strong> &bull; Vetting Score: <strong>{{ record['vetting_score'] }}/{{ record['vetting_total'] }}</strong> &bull; Submitted: {{ record['submitted_at'] }}
            </p>
            <a href="{{ url_for('provisional_pass', ref_code=ref_code) }}" class="btn btn-sm btn-outline">Open Printable Credential / Pass</a>

            {% if record['status'] == 'Approved' %}
              <div class="onboard-box">
                <div class="onboard-banner">APPROVED — LOOK OUT FOR A MESSAGE TO FINISH THE ONBOARDING PROCESS</div>
                <p style="font-size:0.9rem; color:#d1fae5;">
                  Welcome to Vortex Ghost Radar Team! Your application for <strong>{{ record['role'] }}</strong> ({{ ref_code }}) is approved. Watch your email, SMS, or social messages from VGRT Command to complete your final onboarding steps.
                </p>
              </div>
            {% endif %}
          </div>
        {% endif %}
      </div>
    </div>
  </section>
</body>
</html>
"""

PASS_HTML = """
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{{ ref_code }} — VGRT Cadet / Provisional Pass</title>
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
      background: #eef2f6;
      color: #111827;
      padding: 24px;
    }
    .actions {
      max-width: 720px;
      margin: 0 auto 16px;
      display: flex;
      gap: 10px;
      justify-content: flex-end;
    }
    button, a.btn {
      padding: 9px 16px;
      border-radius: 6px;
      border: 1px solid #111827;
      background: #111827;
      color: #fff;
      font-weight: 700;
      text-decoration: none;
      cursor: pointer;
      font-size: 0.9rem;
    }
    a.btn.secondary { background: #fff; color: #111827; }
    .pass-card {
      max-width: 720px;
      margin: 0 auto;
      background: #ffffff;
      border: 2px solid #111827;
      border-radius: 10px;
      padding: 28px;
    }
    .header-band {
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      border-bottom: 2px solid #111827;
      padding-bottom: 14px;
      margin-bottom: 18px;
      gap: 12px;
    }
    .pill {
      display: inline-block;
      border: 1.5px solid #111827;
      padding: 3px 10px;
      border-radius: 4px;
      font-size: 0.78rem;
      font-weight: 800;
      text-transform: uppercase;
      letter-spacing: 0.05em;
    }
    .body-grid {
      display: grid;
      grid-template-columns: 1fr 140px;
      gap: 18px;
      align-items: start;
    }
    .fields {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 12px;
    }
    .box {
      border: 1px solid #cbd5e1;
      border-radius: 6px;
      padding: 10px 12px;
    }
    .label {
      font-size: 0.7rem;
      text-transform: uppercase;
      color: #475569;
      font-weight: 700;
      letter-spacing: 0.04em;
    }
    .val {
      font-size: 0.98rem;
      font-weight: 700;
      margin-top: 2px;
      color: #0f172a;
    }
    .qr-box {
      border: 1.5px solid #111827;
      border-radius: 8px;
      padding: 10px;
      text-align: center;
    }
    .notice {
      margin-top: 18px;
      padding: 10px 12px;
      border: 1px dashed #64748b;
      border-radius: 6px;
      font-size: 0.8rem;
      color: #334155;
    }
    @media (max-width: 600px) {
      .body-grid { grid-template-columns: 1fr; }
      .fields { grid-template-columns: 1fr; }
    }
    @media print {
      body { background: #ffffff; padding: 0; }
      .actions { display: none; }
      .pass-card { border: 2px solid #000; max-width: 100%; }
    }
  </style>
</head>
<body>
  <div class="actions">
    <a class="btn secondary" href="{{ url_for('status_lookup') }}">Status Lookup</a>
    <a class="btn secondary" href="{{ url_for('index') }}">Home</a>
    <button onclick="window.print()">Print / Save PDF</button>
  </div>

  <div class="pass-card">
    <div class="header-band">
      <div>
        <div class="label">Vortex Ghost Radar Team (VGRT) &bull; Sylacauga Weather 24 (SYL24)</div>
        <h1 style="font-size:1.5rem; margin-top:4px;">
          {{ 'Active Division Credential' if a['status'] == 'Approved' else 'Applicant Cadet / Provisional Pass' }}
        </h1>
      </div>
      <div style="text-align:right;">
        <div style="font-weight:900; font-size:1.15rem;">{{ ref_code }}</div>
        <div class="pill" style="margin-top:4px;">{{ a['status'] }}</div>
      </div>
    </div>

    <div class="body-grid">
      <div class="fields">
        <div class="box">
          <div class="label">Personnel Name</div>
          <div class="val">{{ a['full_name'] }}</div>
        </div>
        <div class="box">
          <div class="label">Callsign / Handle</div>
          <div class="val">{{ a['handle'] }}</div>
        </div>
        <div class="box">
          <div class="label">Assigned Division</div>
          <div class="val">{{ a['role'] }}</div>
        </div>
        <div class="box">
          <div class="label">Home State</div>
          <div class="val">{{ a['state'] }}</div>
        </div>
        <div class="box">
          <div class="label">Vetting Scenario Score</div>
          <div class="val">{{ a['vetting_score'] }} / {{ a['vetting_total'] }}</div>
        </div>
        <div class="box">
          <div class="label">Issued Date</div>
          <div class="val">{{ a['submitted_at'] }}</div>
        </div>
      </div>

      <div class="qr-box">
        {{ qr_svg|safe }}
        <div style="font-size:0.68rem; font-weight:700; margin-top:6px; color:#334155;">VERIFY AT /STATUS</div>
      </div>
    </div>

    <div class="notice">
      <strong>Operational Notice:</strong> This pass identifies a registered VGRT applicant or vetted member ({{ ref_code }}). It does not confer law-enforcement authority, emergency vehicle right-of-way, or restricted disaster-zone entry without local agency authorization.
    </div>
  </div>
</body>
</html>
"""

LOGIN_HTML = """
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>VGRT Command Login</title>
  {{ base_style|safe }}
</head>
<body>
  <header>
    <div class="container nav">
      <div class="brand">VGRT COMMAND PORTAL</div>
      <a href="{{ url_for('index') }}" class="btn btn-sm btn-outline">&larr; Back to Landing Page</a>
    </div>
  </header>
  <section>
    <div class="container" style="max-width:440px;">
      <h2>Command Authentication</h2>
      {% with messages = get_flashed_messages(with_categories=true) %}
        {% for category, message in messages %}
          <div class="alert {{ 'alert-error' if category == 'error' else '' }}">{{ message }}</div>
        {% endfor %}
      {% endwith %}
      <div class="form-box">
        <form method="POST">
          <div class="field">
            <label>Command Password</label>
            <input type="password" name="password" required autofocus placeholder="Enter admin password">
          </div>
          <button type="submit" class="btn" style="width:100%;">Access Roster Applications</button>
        </form>
      </div>
    </div>
  </section>
</body>
</html>
"""

ADMIN_HTML = """
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>VGRT Applications Dashboard</title>
  {{ base_style|safe }}
</head>
<body>
  <header>
    <div class="container nav">
      <div class="brand">
        <span>VGRT ROSTER REVIEW</span>
        <span class="badge-live">{{ apps|length }} SHOWN</span>
      </div>
      <div>
        <a href="{{ url_for('export_csv', role=current_role, status=current_status, state=current_state) }}" class="btn btn-sm">Export CSV</a>
        <a href="{{ url_for('backup_json') }}" class="btn btn-sm btn-outline" style="margin-left:6px;">JSON Backup</a>
        <a href="{{ url_for('index') }}" class="btn btn-sm btn-outline" style="margin-left:6px;">Public Page</a>
        <a href="{{ url_for('admin_logout') }}" class="btn btn-sm btn-danger" style="margin-left:6px;">Logout</a>
      </div>
    </div>
  </header>

  <section>
    <div class="container">
      <h2>50-State Roster Coverage Mini-Map</h2>
      <div class="state-map" style="margin-bottom:24px;">
        {% for tile in state_tiles %}
          <a href="{{ url_for('admin_dashboard', state=tile.code if current_state != tile.code else '', role=current_role, status=current_status) }}"
             class="state-tile {{ 'admin-active' if tile.count > 0 else ('active' if tile.base_cov else '') }}"
             style="{{ 'outline:2px solid var(--accent);' if current_state == tile.code else '' }}">
            <strong>{{ tile.code }}</strong>
            <span>{{ tile.count }} app{{ '' if tile.count == 1 else 's' }}</span>
          </a>
        {% endfor %}
      </div>

      <h2>Submitted Applications</h2>
      {% if not is_persistent %}
        <div class="alert alert-warn">
          Storage notice: DB_PATH is <code>{{ db_path }}</code>. Run <code>./backup_db.sh</code> regularly or mount a persistent disk (e.g. <code>/var/data/vgrt_apps.db</code>) before production hosting.
        </div>
      {% endif %}

      {% with messages = get_flashed_messages(with_categories=true) %}
        {% for category, message in messages %}
          <div class="alert {{ 'alert-error' if category == 'error' else '' }}">{{ message }}</div>
        {% endfor %}
      {% endwith %}

      <div class="toolbar">
        <div class="filter-bar">
          <a href="{{ url_for('admin_dashboard', status=current_status, state=current_state) }}" class="btn btn-sm {{ '' if not current_role else 'btn-outline' }}">All Divisions</a>
          {% for role_name, _ in roles %}
          <a href="{{ url_for('admin_dashboard', role=role_name, status=current_status, state=current_state) }}" class="btn btn-sm {{ '' if current_role == role_name else 'btn-outline' }}">{{ role_name }}</a>
          {% endfor %}
        </div>
        <div class="filter-bar">
          <a href="{{ url_for('admin_dashboard', role=current_role, state=current_state) }}" class="btn btn-sm {{ '' if not current_status else 'btn-outline' }}">All Statuses</a>
          {% for st in ['Pending', 'Approved', 'Declined', 'Archived'] %}
          <a href="{{ url_for('admin_dashboard', role=current_role, status=st, state=current_state) }}" class="btn btn-sm {{ '' if current_status == st else 'btn-outline' }}">{{ st }}</a>
          {% endfor %}
          {% if current_state %}
            <a href="{{ url_for('admin_dashboard', role=current_role, status=current_status) }}" class="btn btn-sm btn-outline">Clear {{ current_state }}</a>
          {% endif %}
        </div>
      </div>

      {% if not apps %}
        <div class="form-box" style="text-align:center; color:var(--muted);">
          No applications match the active filters.
        </div>
      {% else %}
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Ref &amp; Applicant</th>
                <th>Division &amp; Score</th>
                <th>Contact</th>
                <th>Certs, Gear &amp; Checklist</th>
                <th>Experience</th>
                <th>Status</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {% for a in apps %}
              {% set ref_code = format_ref_code(a['id']) %}
              <tr>
                <td>
                  <span style="color:var(--accent); font-size:0.78rem; font-weight:700;">{{ ref_code }}</span><br>
                  <strong>{{ a['full_name'] }}</strong><br>
                  <span style="color:var(--muted); font-size:0.82rem;">{{ a['handle'] }}</span><br>
                  <span style="color:var(--muted); font-size:0.75rem;">{{ a['submitted_at'] }}</span>
                </td>
                <td>
                  <strong>{{ a['role'] }}</strong><br>
                  <span style="color:var(--muted);">State: {{ a['state'] }}</span><br>
                  <span style="color:var(--accent); font-size:0.8rem;">Vetting: {{ a['vetting_score'] }}/{{ a['vetting_total'] }}</span>
                </td>
                <td>
                  {{ a['email'] }}<br>
                  <span style="color:var(--muted);">{{ a['phone'] }}</span>
                </td>
                <td style="max-width:240px;">
                  <strong>Certs:</strong> {{ a['certifications'] or 'None' }}<br>
                  <strong>Gear:</strong> {{ a['vehicle_gear'] or 'None' }}<br>
                  <strong>Readiness:</strong> {{ a['checklist_items'] or 'None checked' }}<br>
                  {% if a['cert_file'] %}
                    <a href="{{ url_for('download_cert', app_id=a['id']) }}">View Proof ({{ a['cert_original_name'] or a['cert_file'] }})</a>
                  {% endif %}
                </td>
                <td style="max-width:220px; white-space:pre-wrap;">{{ a['experience'] }}</td>
                <td><span class="status-pill st-{{ a['status'] }}">{{ a['status'] }}</span></td>
                <td>
                  <a href="{{ url_for('applicant_card', app_id=a['id']) }}" class="btn btn-sm btn-outline" style="width:100%; text-align:center; margin-bottom:5px;">Vetting Card</a>
                  <a href="{{ url_for('provisional_pass', ref_code=ref_code) }}" class="btn btn-sm btn-outline" style="width:100%; text-align:center; margin-bottom:5px;">Cadet Pass</a>
                  <form method="POST" action="{{ url_for('update_status', app_id=a['id']) }}" style="display:flex; flex-direction:column; gap:5px; margin-bottom:5px;">
                    <button name="status" value="Approved" class="btn btn-sm" style="background:var(--success); color:#051b11;">Approve</button>
                    <button name="status" value="Pending" class="btn btn-sm btn-outline">Pending</button>
                    <button name="status" value="Declined" class="btn btn-sm btn-outline">Decline</button>
                    <button name="status" value="Archived" class="btn btn-sm btn-outline">Archive</button>
                  </form>
                  <form method="POST" action="{{ url_for('delete_application', app_id=a['id']) }}" onsubmit="return confirm('Permanently delete {{ ref_code }} ({{ a['full_name'] }})?');">
                    <button type="submit" class="btn btn-sm btn-danger" style="width:100%;">Delete</button>
                  </form>
                </td>
              </tr>
              {% endfor %}
            </tbody>
          </table>
        </div>
      {% endif %}
    </div>
  </section>
</body>
</html>
"""

CARD_HTML = """
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{{ ref_code }} — VGRT Vetting Card</title>
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
      background: #eef2f6;
      color: #111827;
      padding: 24px;
    }
    .actions {
      max-width: 760px;
      margin: 0 auto 16px;
      display: flex;
      gap: 10px;
      justify-content: flex-end;
    }
    button, a.btn {
      padding: 9px 16px;
      border-radius: 6px;
      border: 1px solid #111827;
      background: #111827;
      color: #fff;
      font-weight: 700;
      text-decoration: none;
      cursor: pointer;
      font-size: 0.9rem;
    }
    a.btn.secondary { background: #fff; color: #111827; }
    .card {
      max-width: 760px;
      margin: 0 auto;
      background: #ffffff;
      border: 2px solid #111827;
      border-radius: 8px;
      padding: 28px;
    }
    .top {
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      border-bottom: 2px solid #111827;
      padding-bottom: 14px;
      margin-bottom: 18px;
    }
    .grid {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 14px;
      margin-bottom: 18px;
    }
    .box { border: 1px solid #cbd5e1; border-radius: 6px; padding: 12px; }
    .label { font-size: 0.72rem; text-transform: uppercase; color: #475569; font-weight: 700; }
    .val { font-size: 0.98rem; margin-top: 3px; font-weight: 600; }
    .checks { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-top: 14px; }
    .check-item { border: 1px dashed #64748b; padding: 10px; border-radius: 6px; font-size: 0.9rem; }
    @media print {
      body { background: #fff; padding: 0; }
      .actions { display: none; }
      .card { border: 1px solid #000; max-width: 100%; }
    }
  </style>
</head>
<body>
  <div class="actions">
    <a class="btn secondary" href="{{ url_for('admin_dashboard') }}">Back to Roster</a>
    <button onclick="window.print()">Print / Save PDF</button>
  </div>
  <div class="card">
    <div class="top">
      <div>
        <div class="label">Vortex Ghost Radar Team (VGRT) &bull; Sylacauga Weather 24</div>
        <h1 style="font-size:1.55rem; margin-top:4px;">Command Vetting Sheet</h1>
      </div>
      <div style="text-align:right;">
        <div style="font-weight:800; font-size:1.1rem;">{{ ref_code }}</div>
        <div style="font-size:0.88rem; color:#334155;">Status: {{ a['status'] }} | Vetting: {{ a['vetting_score'] }}/{{ a['vetting_total'] }}</div>
      </div>
    </div>

    <div class="grid">
      <div class="box"><div class="label">Full Name</div><div class="val">{{ a['full_name'] }}</div></div>
      <div class="box"><div class="label">Callsign / Handle</div><div class="val">{{ a['handle'] }}</div></div>
      <div class="box"><div class="label">Assigned Division</div><div class="val">{{ a['role'] }}</div></div>
      <div class="box"><div class="label">Home State</div><div class="val">{{ a['state'] }}</div></div>
      <div class="box"><div class="label">Email</div><div class="val">{{ a['email'] }}</div></div>
      <div class="box"><div class="label">Phone</div><div class="val">{{ a['phone'] }}</div></div>
    </div>

    <div class="box" style="margin-bottom:14px;">
      <div class="label">Certifications, Gear &amp; Readiness Checklist</div>
      <div class="val" style="font-weight:400;">
        <strong>Certs:</strong> {{ a['certifications'] or 'None listed' }} &nbsp;|&nbsp;
        <strong>Gear:</strong> {{ a['vehicle_gear'] or 'None listed' }} &nbsp;|&nbsp;
        <strong>Proof File:</strong> {{ a['cert_original_name'] or 'None' }}<br>
        <strong>Readiness Checked:</strong> {{ a['checklist_items'] or 'None checked' }}
      </div>
    </div>

    <div class="box" style="margin-bottom:14px;">
      <div class="label">Experience &amp; Availability</div>
      <div style="margin-top:6px; white-space:pre-wrap; font-size:0.94rem;">{{ a['experience'] }}</div>
    </div>

    <div class="checks">
      <div class="check-item">[ ] Safety &amp; Law Ack ({{ 'Confirmed' if a['safety_ack'] else 'Missing' }})</div>
      <div class="check-item">[ ] Accuracy Ack ({{ 'Confirmed' if a['accuracy_ack'] else 'Missing' }})</div>
      <div class="check-item">[ ] Cert / ID Verified</div>
      <div class="check-item">[ ] Command Interview Complete</div>
    </div>
    <p style="margin-top:16px; font-size:0.78rem; color:#64748b;">Submitted: {{ a['submitted_at'] }}</p>
  </div>
</body>
</html>
"""


def build_qr_badge_svg(ref_code: str) -> str:
    seed = sum(ord(ch) * (idx + 1) for idx, ch in enumerate(ref_code))
    cells = []
    size = 9
    for r in range(size):
        for c in range(size):
            finder = (r < 3 and c < 3) or (r < 3 and c >= size - 3) or (r >= size - 3 and c < 3)
            bit = ((seed >> ((r * size + c) % 24)) ^ (r * 7 + c * 13)) & 1
            if finder or bit:
                cells.append(f'<rect x="{c * 10 + 5}" y="{r * 10 + 5}" width="8" height="8" fill="#111827"/>')
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" width="96" height="96" '
        'role="img" aria-label="Verification Matrix">'
        + "".join(cells)
        + "</svg>"
    )


def query_filtered_apps(selected_role: str, selected_status: str, selected_state: str):
    clauses = []
    params = []
    if selected_role in VALID_ROLES:
        clauses.append("role = ?")
        params.append(selected_role)
    if selected_status in VALID_STATUSES:
        clauses.append("status = ?")
        params.append(selected_status)
    if selected_state in VALID_STATES:
        clauses.append("state = ?")
        params.append(selected_state)
    sql = "SELECT * FROM applications"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY id DESC"
    with get_db() as conn:
        return conn.execute(sql, params).fetchall()


@app.route("/")
def index():
    last_ref_code = session.pop("last_ref_code", None)
    return render_template_string(
        INDEX_HTML,
        base_style=BASE_STYLE,
        roles=ROLES,
        states=US_STATES,
        active_states=get_active_coverage_states(),
        ticker_items=get_nws_ticker_items(),
        scenarios=VETTING_SCENARIOS,
        checklists_json=json.dumps(DIVISION_CHECKLISTS),
        last_ref_code=last_ref_code,
    )


@app.route("/apply", methods=["POST"])
def submit_application():
    if request.form.get("website_hp", "").strip():
        flash("Application received.", "success")
        return redirect(url_for("index") + "#apply")

    full_name = request.form.get("full_name", "").strip()
    handle = request.form.get("handle", "").strip()
    email = request.form.get("email", "").strip()
    phone = request.form.get("phone", "").strip()
    state = request.form.get("state", "").strip()
    role = request.form.get("role", "").strip()
    certifications = request.form.get("certifications", "").strip()
    vehicle_gear = request.form.get("vehicle_gear", "").strip()
    experience = request.form.get("experience", "").strip()
    safety_ack = 1 if request.form.get("safety_ack") == "1" else 0
    accuracy_ack = 1 if request.form.get("accuracy_ack") == "1" else 0

    allowed_checklist = set(DIVISION_CHECKLISTS.get(role, []))
    selected_items = [
        item for item in request.form.getlist("readiness_items") if item in allowed_checklist
    ]
    checklist_str = "; ".join(selected_items)

    score = 0
    for sc in VETTING_SCENARIOS:
        ans = request.form.get(sc["id"], "").strip().upper()
        if ans not in {"A", "B", "C"}:
            flash("Please answer all 3 Vetting Challenge scenarios before submitting.", "error")
            return redirect(url_for("index") + "#apply")
        if ans == sc["answer"]:
            score += 1

    if (
        not all([full_name, handle, email, phone, state, role, experience])
        or state not in VALID_STATES
        or role not in VALID_ROLES
        or not safety_ack
        or not accuracy_ack
    ):
        flash(
            "Complete all required fields, select a valid US state and division, and check both safety/accuracy boxes.",
            "error",
        )
        return redirect(url_for("index") + "#apply")

    stored_name = None
    original_name = None
    upload = request.files.get("cert_file")
    if upload and upload.filename:
        original_name = secure_filename(upload.filename)
        ext = os.path.splitext(original_name)[1].lower()
        if ext not in ALLOWED_EXTS:
            flash("Unsupported proof file type. Use PDF, PNG, JPG, JPEG, or WEBP.", "error")
            return redirect(url_for("index") + "#apply")
        stored_name = f"{uuid.uuid4().hex}{ext}"
        upload.save(os.path.join(get_upload_dir(), stored_name))

    submitted_at = datetime.now().strftime("%Y-%m-%d %I:%M %p")
    with get_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO applications
            (full_name, handle, email, phone, state, role, certifications, vehicle_gear, checklist_items, vetting_score, vetting_total, cert_file, cert_original_name, experience, safety_ack, accuracy_ack, submitted_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                full_name,
                handle,
                email,
                phone,
                state,
                role,
                certifications,
                vehicle_gear,
                checklist_str,
                score,
                len(VETTING_SCENARIOS),
                stored_name,
                original_name,
                experience,
                safety_ack,
                accuracy_ack,
                submitted_at,
            ),
        )
        conn.commit()
        ref_code = format_ref_code(cur.lastrowid)

    session["last_ref_code"] = ref_code
    flash(
        f"Application received ({ref_code}) — Vetting Challenge Score: {score}/{len(VETTING_SCENARIOS)}.",
        "success",
    )
    return redirect(url_for("index") + "#apply")


@app.route("/pass/<ref_code>")
def provisional_pass(ref_code):
    app_id = parse_ref_code(ref_code)
    if not app_id:
        flash("Invalid reference code.", "error")
        return redirect(url_for("status_lookup"))
    with get_db() as conn:
        row = conn.execute("SELECT * FROM applications WHERE id = ?", (app_id,)).fetchone()
    if not row:
        flash("Application pass not found.", "error")
        return redirect(url_for("status_lookup"))
    formatted = format_ref_code(row["id"])
    return render_template_string(
        PASS_HTML,
        a=row,
        ref_code=formatted,
        qr_svg=build_qr_badge_svg(formatted),
    )


@app.route("/status", methods=["GET", "POST"])
def status_lookup():
    ref_code = ""
    email = ""
    record = None
    if request.method == "POST":
        ref_code = request.form.get("ref_code", "").strip().upper()
        email = request.form.get("email", "").strip().lower()
        app_id = parse_ref_code(ref_code)
        if not app_id or not email:
            flash("Enter a valid reference code (e.g. VGRT-00001) and email address.", "error")
        else:
            with get_db() as conn:
                record = conn.execute(
                    "SELECT id, full_name, handle, role, state, vetting_score, vetting_total, status, submitted_at FROM applications WHERE id = ? AND lower(email) = ?",
                    (app_id, email),
                ).fetchone()
            if not record:
                flash("No matching application found for that reference code and email.", "error")
            else:
                ref_code = format_ref_code(record["id"])
    return render_template_string(
        STATUS_HTML,
        base_style=BASE_STYLE,
        ref_code=ref_code,
        email=email,
        record=record,
    )


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        if request.form.get("password") == ADMIN_PASSWORD:
            session["is_admin"] = True
            return redirect(url_for("admin_dashboard"))
        flash("Invalid command password.", "error")
    return render_template_string(LOGIN_HTML, base_style=BASE_STYLE)


@app.route("/admin/logout")
def admin_logout():
    session.pop("is_admin", None)
    return redirect(url_for("index"))


@app.route("/admin")
@admin_required
def admin_dashboard():
    selected_role = request.args.get("role", "").strip()
    selected_status = request.args.get("status", "").strip()
    selected_state = request.args.get("state", "").strip().upper()

    with get_db() as conn:
        state_rows = conn.execute("SELECT state FROM applications").fetchall()
    counts = Counter(r["state"] for r in state_rows)
    state_tiles = [
        {
            "code": code,
            "count": counts.get(code, 0),
            "base_cov": code in BASE_COVERAGE_STATES,
        }
        for code, _ in US_STATES
    ]

    apps = query_filtered_apps(selected_role, selected_status, selected_state)
    return render_template_string(
        ADMIN_HTML,
        base_style=BASE_STYLE,
        apps=apps,
        roles=ROLES,
        state_tiles=state_tiles,
        current_role=selected_role if selected_role in VALID_ROLES else "",
        current_status=selected_status if selected_status in VALID_STATUSES else "",
        current_state=selected_state if selected_state in VALID_STATES else "",
        db_path=DB_PATH,
        is_persistent=is_persistent_db_path(),
        format_ref_code=format_ref_code,
    )


@app.route("/admin/card/<int:app_id>")
@admin_required
def applicant_card(app_id):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM applications WHERE id = ?", (app_id,)).fetchone()
    if not row:
        flash("Application not found.", "error")
        return redirect(url_for("admin_dashboard"))
    return render_template_string(CARD_HTML, a=row, ref_code=format_ref_code(row["id"]))


@app.route("/admin/cert/<int:app_id>")
@admin_required
def download_cert(app_id):
    with get_db() as conn:
        row = conn.execute(
            "SELECT cert_file, cert_original_name FROM applications WHERE id = ?",
            (app_id,),
        ).fetchone()
    if not row or not row["cert_file"]:
        flash("No uploaded certificate file on record.", "error")
        return redirect(url_for("admin_dashboard"))
    return send_from_directory(
        get_upload_dir(),
        row["cert_file"],
        as_attachment=False,
        download_name=row["cert_original_name"] or row["cert_file"],
    )


@app.route("/admin/status/<int:app_id>", methods=["POST"])
@admin_required
def update_status(app_id):
    new_status = request.form.get("status", "Pending")
    if new_status in VALID_STATUSES:
        with get_db() as conn:
            conn.execute("UPDATE applications SET status = ? WHERE id = ?", (new_status, app_id))
            conn.commit()
        flash(f"{format_ref_code(app_id)} marked as {new_status}.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/delete/<int:app_id>", methods=["POST"])
@admin_required
def delete_application(app_id):
    with get_db() as conn:
        row = conn.execute("SELECT cert_file FROM applications WHERE id = ?", (app_id,)).fetchone()
        conn.execute("DELETE FROM applications WHERE id = ?", (app_id,))
        conn.commit()
    if row and row["cert_file"]:
        cert_path = os.path.join(get_upload_dir(), row["cert_file"])
        if os.path.isfile(cert_path):
            os.remove(cert_path)
    flash(f"{format_ref_code(app_id)} permanently deleted.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/export.csv")
@admin_required
def export_csv():
    selected_role = request.args.get("role", "").strip()
    selected_status = request.args.get("status", "").strip()
    selected_state = request.args.get("state", "").strip().upper()
    apps = query_filtered_apps(selected_role, selected_status, selected_state)

    buf = io.StringIO()
    writer = csv.writer(buf)
    cols = [
        "id", "ref_code", "full_name", "handle", "email", "phone", "state", "role",
        "certifications", "vehicle_gear", "checklist_items", "vetting_score",
        "vetting_total", "cert_original_name", "experience", "safety_ack",
        "accuracy_ack", "status", "submitted_at",
    ]
    writer.writerow(cols)
    for a in apps:
        writer.writerow([
            a["id"], format_ref_code(a["id"]), a["full_name"], a["handle"],
            a["email"], a["phone"], a["state"], a["role"], a["certifications"],
            a["vehicle_gear"], a["checklist_items"], a["vetting_score"],
            a["vetting_total"], a["cert_original_name"], a["experience"],
            a["safety_ack"], a["accuracy_ack"], a["status"], a["submitted_at"],
        ])

    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    return Response(
        buf.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename=vgrt_roster_{stamp}.csv"},
    )


@app.route("/admin/backup.json")
@admin_required
def backup_json():
    with get_db() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM applications ORDER BY id DESC").fetchall()]
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    payload = json.dumps({"exported_at": stamp, "count": len(rows), "applications": rows}, indent=2)
    return Response(
        payload,
        mimetype="application/json",
        headers={"Content-Disposition": f"attachment; filename=vgrt_backup_{stamp}.json"},
    )



PARTNERS_HTML = """
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>VGRT Partnership Application Portal</title>
  {{ base_style|safe }}
</head>
<body>
  <header>
    <div class="container nav">
      <div class="brand">VGRT PARTNERSHIP PORTAL</div>
      <div>
        <a href="{{ url_for('index') }}" class="btn btn-sm btn-outline">Personnel Apply</a>
        <a href="{{ url_for('status_lookup') }}" class="btn btn-sm btn-outline" style="margin-left:6px;">Status Lookup</a>
        <a href="{{ url_for('admin_dashboard') }}" class="btn btn-sm btn-outline" style="margin-left:6px;">Command Login</a>
      </div>
    </div>
  </header>
  <section>
    <div class="container" style="max-width:780px;">
      <h2>Team &amp; Organization Partnership Application</h2>
      <p style="color:var(--muted); margin-bottom:18px;">
        For storm-chasing teams, weather networks, emergency support groups, and media outlets looking to coordinate data, coverage, or response with VGRT.
      </p>
      {% with messages = get_flashed_messages(with_categories=true) %}
        {% for category, message in messages %}
          <div class="alert {{ 'alert-error' if category == 'error' else '' }}">{{ message }}</div>
        {% endfor %}
      {% endwith %}
      <div class="form-box">
        <form method="POST" action="{{ url_for('submit_partnership') }}">
          <div class="grid-2">
            <div class="field">
              <label>Team / Organization Name *</label>
              <input type="text" name="org_name" required placeholder="e.g. Gulf Coast Spotter Network">
            </div>
            <div class="field">
              <label>Primary Contact Name *</label>
              <input type="text" name="contact_name" required placeholder="Full name">
            </div>
          </div>
          <div class="grid-2">
            <div class="field">
              <label>Contact Email *</label>
              <input type="email" name="email" required placeholder="ops@example.org">
            </div>
            <div class="field">
              <label>Phone Number *</label>
              <input type="tel" name="phone" required placeholder="(256) 555-0140">
            </div>
          </div>
          <div class="grid-2">
            <div class="field">
              <label>Primary State *</label>
              <select name="state" required>
                <option value="">Select state...</option>
                {% for code, name in states %}
                <option value="{{ code }}">{{ name }} ({{ code }})</option>
                {% endfor %}
              </select>
            </div>
            <div class="field">
              <label>Partnership Type *</label>
              <select name="partner_type" required>
                <option value="Field / Chaser Team">Field / Chaser Team</option>
                <option value="Radar / Weather Network">Radar / Weather Network</option>
                <option value="Emergency / Recovery Org">Emergency / Recovery Org</option>
                <option value="Media / Broadcast">Media / Broadcast</option>
              </select>
            </div>
          </div>
          <div class="grid-2">
            <div class="field">
              <label>Coverage Corridor / States</label>
              <input type="text" name="coverage_area" placeholder="e.g. AL, MS, TN, GA">
            </div>
            <div class="field">
              <label>Website or Social Handle</label>
              <input type="text" name="website_or_handle" placeholder="https://... or @handle">
            </div>
          </div>
          <div class="field">
            <label>Partnership Proposal &amp; Capabilities *</label>
            <textarea name="proposal" rows="4" required placeholder="How would your team coordinate with VGRT during severe weather or recovery?"></textarea>
          </div>
          <button type="submit" class="btn">Submit Partnership Application</button>
        </form>
      </div>

      <h2 style="margin-top:34px;">Submitted Partnership Requests</h2>
      <div class="table-wrap">
        <table>
          <thead>
            <tr><th>Team / Org</th><th>Type</th><th>State</th><th>Status</th><th>Submitted</th></tr>
          </thead>
          <tbody>
            {% for p in partners %}
            <tr>
              <td><strong>{{ p['org_name'] }}</strong><br><span style="color:var(--muted); font-size:0.8rem;">{{ p['coverage_area'] or 'Nationwide' }}</span></td>
              <td>{{ p['partner_type'] }}</td>
              <td>{{ p['state'] }}</td>
              <td><span class="status-pill st-{{ p['status'] }}">{{ p['status'] }}</span></td>
              <td>{{ p['submitted_at'] }}</td>
            </tr>
            {% else %}
            <tr><td colspan="5" style="color:var(--muted); text-align:center;">No partnership applications submitted yet.</td></tr>
            {% endfor %}
          </tbody>
        </table>
      </div>
    </div>
  </section>
</body>
</html>
"""

@app.route("/partners")
def partners_portal():
    with get_db() as conn:
        partners = conn.execute(
            "SELECT id, org_name, state, partner_type, coverage_area, status, submitted_at FROM partnerships ORDER BY id DESC"
        ).fetchall()
    return render_template_string(PARTNERS_HTML, base_style=BASE_STYLE, states=US_STATES, partners=partners)

@app.route("/partners/apply", methods=["POST"])
def submit_partnership():
    org_name = request.form.get("org_name", "").strip()
    contact_name = request.form.get("contact_name", "").strip()
    email = request.form.get("email", "").strip()
    phone = request.form.get("phone", "").strip()
    state = request.form.get("state", "").strip().upper()
    partner_type = request.form.get("partner_type", "").strip()
    coverage_area = request.form.get("coverage_area", "").strip()
    website_or_handle = request.form.get("website_or_handle", "").strip()
    proposal = request.form.get("proposal", "").strip()
    if not all([org_name, contact_name, email, phone, state, partner_type, proposal]) or state not in VALID_STATES:
        flash("Complete all required partnership fields and select a valid state.", "error")
        return redirect(url_for("partners_portal"))
    submitted_at = datetime.now().strftime("%Y-%m-%d %I:%M %p")
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO partnerships
            (org_name, contact_name, email, phone, state, partner_type, coverage_area, website_or_handle, proposal, submitted_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (org_name, contact_name, email, phone, state, partner_type, coverage_area, website_or_handle, proposal, submitted_at),
        )
        conn.commit()
    flash("Partnership application submitted for VGRT Command review.", "success")
    return redirect(url_for("partners_portal"))

@app.route("/admin/partners/status/<int:partner_id>", methods=["POST"])
@admin_required
def update_partner_status(partner_id):
    new_status = request.form.get("status", "Pending")
    if new_status in VALID_STATUSES:
        with get_db() as conn:
            conn.execute("UPDATE partnerships SET status = ? WHERE id = ?", (new_status, partner_id))
            conn.commit()
        flash(f"Partnership #{partner_id} marked as {new_status}.", "success")
    return redirect(url_for("admin_dashboard"))

init_db()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=True)
