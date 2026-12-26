import asyncio
import csv
import os
import random
import sqlite3
import xml.etree.ElementTree as ET
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from groq import Groq

load_dotenv()

GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
BAILEYS_PORT = int(os.getenv("BAILEYS_PORT", "3001"))
BAILEYS_URL = f"http://127.0.0.1:{BAILEYS_PORT}"
SEND_INTERVAL_MIN = int(os.getenv("SEND_INTERVAL_MIN_SECONDS", "30"))
SEND_INTERVAL_MAX = int(os.getenv("SEND_INTERVAL_MAX_SECONDS", "60"))
HOSTINGER_API_URL = os.getenv("HOSTINGER_API_URL", "https://sukhdam.com/whatsapp-bot/api.php")
DASHBOARD_PASSWORD = os.getenv("DASHBOARD_PASSWORD", "fonestand")
DB_PATH = Path("sent_log.db")

groq_client = Groq(api_key=GROQ_API_KEY) if GROQ_API_KEY else None

campaign_state = {
    "running": False,
    "last_sent_at": None,
    "last_error": None,
    "current_target": None,
}
campaign_task: asyncio.Task | None = None


def init_db() -> None:
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sent_messages (
                phone TEXT PRIMARY KEY,
                party_name TEXT,
                message TEXT,
                sent_at TEXT
            )
            """
        )
        conn.commit()


def is_already_sent(phone: str) -> bool:
    with sqlite3.connect(DB_PATH) as conn:
        cur = conn.execute("SELECT 1 FROM sent_messages WHERE phone = ?", (phone,))
        return cur.fetchone() is not None


def mark_sent(phone: str, party_name: str, message: str) -> None:
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO sent_messages (phone, party_name, message, sent_at) VALUES (?, ?, ?, ?)",
            (phone, party_name, message, datetime.now().isoformat(timespec="seconds")),
        )
        conn.commit()


def get_sent_logs(limit: int = 20) -> list[dict]:
    with sqlite3.connect(DB_PATH) as conn:
        cur = conn.execute(
            "SELECT phone, party_name, message, sent_at FROM sent_messages ORDER BY sent_at DESC LIMIT ?",
            (limit,),
        )
        return [
            {"phone": r[0], "party_name": r[1], "message": r[2], "sent_at": r[3]}
            for r in cur.fetchall()
        ]


def get_sent_count() -> int:
    with sqlite3.connect(DB_PATH) as conn:
        cur = conn.execute("SELECT COUNT(*) FROM sent_messages")
        return cur.fetchone()[0]


def load_customers_from_xlsx(path: Path = Path("customers_vendors.xlsx")) -> list[dict]:
    if not path.exists():
        return []
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(path) as z:
        ss_root = ET.fromstring(z.read("xl/sharedStrings.xml"))
        strings = [si.find("m:t", ns).text or "" for si in ss_root.findall("m:si", ns)]
        sh_root = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
        rows = sh_root.findall(".//m:row", ns)

    customers = []
    for r in rows[1:]:  # skip header
        vals = [strings[int(c.find("m:v", ns).text)] for c in r.findall("m:c", ns)]
        if len(vals) < 2:
            continue
        name = vals[0].strip()
        phones = [p.strip() for p in vals[1].split(",") if p.strip()]
        items = vals[4].strip() if len(vals) > 4 else ""
        if name and phones:
            customers.append({"name": name, "phone": phones[0], "items": items})
    return customers


def load_finished_goods(path: Path = Path("finished_goods.csv")) -> list[dict]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return [
            {
                "code": r.get("Item Code", ""),
                "name": r.get("Name", ""),
                "stock": r.get("Stock On Hand", "0"),
                "price": r.get("Selling Price", "0"),
            }
            for r in csv.DictReader(f)
            if float(r.get("Stock On Hand") or 0) > 0
        ]


def generate_personalized_message(party_name: str, past_items: str, ready_stock: list[dict]) -> str:
    clean_name = party_name.lstrip("0 ,").strip()
    stock_summary = ", ".join(
        f"{item['name']} (Ready: {item['stock']} pcs)" for item in ready_stock[:12]
    )
    if not groq_client:
        greeting = f"Hello {clean_name}," if clean_name else "Hello,"
        return (
            f"{greeting}\n\n"
            f"Greetings from Allways Creative Pvt Ltd! We have fresh ready stock available "
            f"in our mobile stands & furniture range. Let us know if you'd like our latest wholesale catalogue & pricing."
        )

    prompt = f"""You are a friendly, genuine team member at Allways Creative Pvt Ltd writing a personal WhatsApp message to a business contact.
Write a warm, natural, human-sounding message—like a real person checking in, not an automated sales blast or a stiff template.

Contact Name: {clean_name or 'Unknown'}
Previous items/notes from our records: {past_items or 'Mobile stands / general wholesale'}
Our Ready Stock Highlights: {stock_summary}

Guidelines:
- Start with a warm, natural greeting.
  - If Contact Name looks like a street address, floor/building/complex, or is "Unknown" (e.g. "1st Floor Samra Complex", "NEAR JHANDA CHOWK, HAZARIBAG"), DO NOT use it in the greeting—just say "Hi there, hope you're doing well!" or "Hello, hope business is going great!".
  - If Contact Name is a business/company name (e.g., Traders, Electronics, Engineering Works, Enterprises, Pvt Ltd), use clean title-case and address them as a team (e.g., "Hi Excel Engineering Works team, hope you're all doing well!").
  - If it's a person's name, greet them personally (e.g., "Hi Rajesh ji, hope you're doing well!").
- Ease into the message naturally instead of jumping straight into a hard pitch.
- If their previous items mention something specific (e.g. chair, stool, stand, card holder), casually bring it up and mention that fresh stock is ready along with the available quantity (e.g., pcs ready).
- Naturally include the available quantity from Our Ready Stock Highlights when mentioning items.
- Keep it conversational, light, and easy to reply to (3-4 short, natural lines)—ask if they'd like an update or if anything is needed this week rather than pushing for an immediate order.
- Never use placeholders like [Your Name]. Sign off simply as "Allways Creative Pvt Ltd" if needed.
- Avoid robotic phrases, bullet points, hashtags, or markdown. Plain, natural WhatsApp text only."""

    resp = groq_client.chat.completions.create(
        model=os.getenv("GROQ_MODEL", "openai/gpt-oss-120b"),
        messages=[{"role": "user", "content": prompt}],
        temperature=0.85,
        max_tokens=1024,
    )
    content = (resp.choices[0].message.content or "").strip()
    if not content:
        return (
            f"Hello {party_name},\n\n"
            f"Greetings from Allways Creative Pvt Ltd! We have fresh ready stock available "
            f"in our mobile stands & furniture range. Let us know if you'd like our latest wholesale catalogue & pricing."
        )
    return content


async def campaign_loop() -> None:
    async with httpx.AsyncClient(timeout=20.0) as client:
        while campaign_state["running"]:
            # Check WhatsApp connection
            try:
                st = (await client.get(f"{BAILEYS_URL}/status")).json()
                if st.get("status") != "connected":
                    campaign_state["last_error"] = "WhatsApp disconnected. Waiting..."
                    await asyncio.sleep(5)
                    continue
            except Exception as exc:
                campaign_state["last_error"] = f"Bridge error: {exc}"
                await asyncio.sleep(5)
                continue

            # Fetch next unsent target from Hostinger SQLite backend
            try:
                nxt = (await client.get(f"{HOSTINGER_API_URL}?action=next_target")).json()
                if not nxt.get("ok"):
                    campaign_state["last_error"] = nxt.get("message", "All vendors messaged!")
                    break
                cust = nxt["target"]
                ready_stock = nxt.get("ready_stock", [])
            except Exception as exc:
                campaign_state["last_error"] = f"Hostinger API error: {exc}"
                await asyncio.sleep(5)
                continue

            phone = cust["phone"]
            campaign_state["current_target"] = f"{cust['name']} ({phone})"
            try:
                msg = await asyncio.to_thread(
                    generate_personalized_message, cust["name"], cust.get("items", ""), ready_stock
                )
                res = await client.post(
                    f"{BAILEYS_URL}/send", json={"phone": phone, "message": msg}
                )
                data = res.json()
                if res.status_code == 200 and data.get("ok"):
                    await client.post(
                        f"{HOSTINGER_API_URL}?action=mark_sent",
                        json={"phone": phone, "party_name": cust["name"], "message": msg},
                    )
                    campaign_state["last_sent_at"] = datetime.now().isoformat(timespec="seconds")
                    campaign_state["last_error"] = None
                else:
                    err_msg = data.get("error", "Send failed")
                    campaign_state["last_error"] = err_msg
                    if "bad-request" in err_msg.lower() or "not on whatsapp" in err_msg.lower():
                        await client.post(
                            f"{HOSTINGER_API_URL}?action=mark_sent",
                            json={"phone": phone, "party_name": cust["name"], "message": f"[SKIPPED: {err_msg}]"},
                        )
            except Exception as exc:
                campaign_state["last_error"] = str(exc)

            # Wait a random interval (30s to 60s by default) before next message
            wait_seconds = random.randint(SEND_INTERVAL_MIN, SEND_INTERVAL_MAX)
            for _ in range(wait_seconds):
                if not campaign_state["running"]:
                    break
                await asyncio.sleep(1)

    campaign_state["running"] = False
    campaign_state["current_target"] = None


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield
    campaign_state["running"] = False


app = FastAPI(title="Allways Creative WhatsApp Campaign", lifespan=lifespan)


def is_authenticated(request: Request) -> bool:
    return request.cookies.get("dashboard_auth") == DASHBOARD_PASSWORD


def require_auth(request: Request):
    if not is_authenticated(request):
        raise HTTPException(status_code=401, detail="Unauthorized")


@app.post("/login")
async def login(password: str = Form(...)):
    if password == DASHBOARD_PASSWORD:
        resp = RedirectResponse(url="/", status_code=303)
        resp.set_cookie(key="dashboard_auth", value=DASHBOARD_PASSWORD, httponly=True, samesite="lax")
        return resp
    return RedirectResponse(url="/?error=1", status_code=303)


@app.get("/api/status")
async def api_status(request: Request):
    require_auth(request)
    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            wa = (await client.get(f"{BAILEYS_URL}/status")).json()
        except Exception:
            wa = {"status": "bridge_offline", "qrDataUrl": None}

        try:
            h_stats = (await client.get(f"{HOSTINGER_API_URL}?action=stats")).json()
        except Exception:
            h_stats = {"total_vendors": 0, "sent_count": 0, "remaining": 0, "logs": []}

    return {
        "whatsapp": wa,
        "campaign": campaign_state,
        "stats": {
            "total_vendors": h_stats.get("total_vendors", 0),
            "sent_count": h_stats.get("sent_count", 0),
            "remaining": h_stats.get("remaining", 0),
        },
        "logs": h_stats.get("logs", []),
    }


@app.post("/api/wa/connect")
async def api_wa_connect(request: Request):
    require_auth(request)
    async with httpx.AsyncClient(timeout=10.0) as client:
        r = await client.post(f"{BAILEYS_URL}/connect")
        return r.json()


@app.post("/api/wa/logout")
async def api_wa_logout(request: Request):
    require_auth(request)
    campaign_state["running"] = False
    async with httpx.AsyncClient(timeout=10.0) as client:
        r = await client.post(f"{BAILEYS_URL}/logout")
        return r.json()


@app.post("/api/campaign/start")
async def api_campaign_start(request: Request):
    require_auth(request)
    global campaign_task
    if campaign_state["running"]:
        return {"ok": True, "message": "Already running"}
    if not GROQ_API_KEY:
        raise HTTPException(status_code=400, detail="GROQ_API_KEY not configured")
    campaign_state["running"] = True
    campaign_state["last_error"] = None
    campaign_task = asyncio.create_task(campaign_loop())
    return {"ok": True}


@app.post("/api/campaign/stop")
async def api_campaign_stop(request: Request):
    require_auth(request)
    campaign_state["running"] = False
    return {"ok": True}


@app.post("/api/test-send")
async def api_test_send(request: Request):
    require_auth(request)
    async with httpx.AsyncClient(timeout=20.0) as client:
        try:
            wa = (await client.get(f"{BAILEYS_URL}/status")).json()
        except Exception as exc:
            return {"ok": False, "error": f"Baileys offline: {exc}"}

        if wa.get("status") != "connected" or not wa.get("user", {}).get("id"):
            return {"ok": False, "error": "WhatsApp not connected"}

        self_phone = wa["user"]["id"].split(":")[0].split("@")[0]
        ready_stock = []
        hostinger_ok = False
        try:
            h_res = (await client.get(f"{HOSTINGER_API_URL}?action=stats")).json()
            ready_stock = h_res.get("ready_stock", [])
            hostinger_ok = True
        except Exception:
            pass

        try:
            msg = generate_personalized_message("Test Team", "Folding Mobile Stand", ready_stock)
        except Exception as exc:
            return {"ok": False, "hostinger_ok": hostinger_ok, "error": f"Groq error: {exc}"}

        try:
            res = await client.post(
                f"{BAILEYS_URL}/send",
                json={"phone": self_phone, "message": msg},
            )
            data = res.json()
            if res.status_code == 200 and data.get("ok"):
                return {"ok": True, "hostinger_ok": hostinger_ok, "groq_ok": True, "wa_ok": True, "phone": self_phone, "message": msg}
            return {"ok": False, "hostinger_ok": hostinger_ok, "groq_ok": True, "wa_ok": False, "error": data.get("error", "Send failed")}
        except Exception as exc:
            return {"ok": False, "hostinger_ok": hostinger_ok, "groq_ok": True, "wa_ok": False, "error": f"Send error: {exc}"}


@app.get("/", response_class=HTMLResponse)
async def index(request: Request, error: int = 0):
    if not is_authenticated(request):
        err_html = '<p style="color:#f87171;margin-top:0;">Incorrect password.</p>' if error else ""
        return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Login — Allways Creative</title>
  <style>
    body {{ font-family: system-ui, -apple-system, sans-serif; background: #0f172a; color: #e2e8f0; margin: 0; display: flex; align-items: center; justify-content: center; min-height: 100vh; }}
    .card {{ background: #1e293b; border: 1px solid #334155; border-radius: 12px; padding: 28px; width: 100%; max-width: 340px; }}
    h1 {{ font-size: 1.25rem; margin: 0 0 16px; color: #38bdf8; }}
    input {{ width: 100%; box-sizing: border-box; padding: 10px 12px; border-radius: 8px; border: 1px solid #475569; background: #0f172a; color: #e2e8f0; margin-bottom: 14px; font-size: 1rem; }}
    button {{ width: 100%; padding: 10px 16px; border: none; border-radius: 8px; font-weight: 600; cursor: pointer; background: #0284c7; color: white; font-size: 1rem; }}
  </style>
</head>
<body>
  <div class="card">
    <h1>Dashboard Login</h1>
    {err_html}
    <form method="post" action="/login">
      <input type="password" name="password" placeholder="Enter password" required autofocus />
      <button type="submit">Unlock Dashboard</button>
    </form>
  </div>
</body>
</html>"""
    return """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Allways Creative — WhatsApp Vendor Outreach</title>
  <style>
    body { font-family: system-ui, -apple-system, sans-serif; background: #0f172a; color: #e2e8f0; margin: 0; padding: 24px; }
    .container { max-width: 900px; margin: 0 auto; }
    h1 { font-size: 1.5rem; margin-bottom: 16px; color: #38bdf8; }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 16px; margin-bottom: 20px; }
    .card { background: #1e293b; border: 1px solid #334155; border-radius: 12px; padding: 18px; }
    .btn { padding: 10px 16px; border: none; border-radius: 8px; font-weight: 600; cursor: pointer; margin-right: 8px; }
    .btn-primary { background: #0284c7; color: white; }
    .btn-success { background: #16a34a; color: white; }
    .btn-danger { background: #dc2626; color: white; }
    .btn-secondary { background: #475569; color: white; }
    .qr-box img { max-width: 220px; border-radius: 8px; background: white; padding: 8px; margin-top: 12px; }
    .stat { font-size: 1.6rem; font-weight: 700; color: #f8fafc; }
    .label { font-size: 0.85rem; color: #94a3b8; }
    .log-item { border-bottom: 1px solid #334155; padding: 10px 0; font-size: 0.9rem; }
    .badge { display: inline-block; padding: 3px 8px; border-radius: 999px; font-size: 0.75rem; font-weight: 600; background: #334155; }
  </style>
</head>
<body>
  <div class="container">
    <h1>Allways Creative — WhatsApp Vendor Outreach</h1>
    <div class="grid">
      <div class="card">
        <div class="label">WhatsApp Connection</div>
        <p>Status: <span id="wa-status" class="badge">checking...</span></p>
        <button class="btn btn-primary" onclick="connectWA()">Connect / Show QR</button>
        <button class="btn btn-secondary" onclick="logoutWA()">Logout</button>
        <div id="qr-box" class="qr-box"></div>
      </div>
      <div class="card">
        <div class="label">Campaign Control (1 msg / min)</div>
        <p>State: <span id="camp-status" class="badge">stopped</span></p>
        <button class="btn btn-success" onclick="startCampaign()">Start</button>
        <button class="btn btn-danger" onclick="stopCampaign()">Stop</button>
        <button class="btn btn-primary" onclick="testSend()">Test Send</button>
        <p id="camp-target" class="label" style="margin-top:10px;"></p>
        <p id="test-result" style="color:#4ade80;font-size:0.85rem;"></p>
        <p id="camp-error" style="color:#f87171;font-size:0.85rem;"></p>
      </div>
      <div class="card">
        <div class="label">Progress</div>
        <div style="display:flex; gap:20px; margin-top:10px;">
          <div><div id="stat-total" class="stat">0</div><div class="label">Total</div></div>
          <div><div id="stat-sent" class="stat" style="color:#4ade80;">0</div><div class="label">Sent</div></div>
          <div><div id="stat-rem" class="stat" style="color:#38bdf8;">0</div><div class="label">Left</div></div>
        </div>
      </div>
    </div>
    <div class="card">
      <div class="label" style="margin-bottom:8px;">Recent Sent Messages (Never Re-Messaged)</div>
      <div id="logs"></div>
    </div>
  </div>
  <script>
    async function connectWA() { await fetch('/api/wa/connect', { method: 'POST' }); refresh(); }
    async function logoutWA() { await fetch('/api/wa/logout', { method: 'POST' }); refresh(); }
    async function startCampaign() { await fetch('/api/campaign/start', { method: 'POST' }); refresh(); }
    async function stopCampaign() { await fetch('/api/campaign/stop', { method: 'POST' }); refresh(); }
    async function testSend() {
      const tr = document.getElementById('test-result');
      const ce = document.getElementById('camp-error');
      tr.textContent = 'Testing Groq + Hostinger + WhatsApp...';
      ce.textContent = '';
      const res = await fetch('/api/test-send', { method: 'POST' });
      const data = await res.json();
      if (data.ok) {
        tr.textContent = `Test sent to ${data.phone}! (Hostinger: ${data.hostinger_ok ? 'OK' : 'Skipped'}, Groq: OK, WhatsApp: OK)`;
      } else {
        tr.textContent = '';
        ce.textContent = `Test failed: ${data.error}`;
      }
    }
    async function refresh() {
      const res = await fetch('/api/status');
      const data = await res.json();
      document.getElementById('wa-status').textContent = data.whatsapp.status;
      const qrBox = document.getElementById('qr-box');
      qrBox.innerHTML = data.whatsapp.qrDataUrl ? `<img src="${data.whatsapp.qrDataUrl}" alt="Scan QR" />` : '';
      document.getElementById('camp-status').textContent = data.campaign.running ? 'running' : 'stopped';
      document.getElementById('camp-target').textContent = data.campaign.current_target ? 'Current: ' + data.campaign.current_target : '';
      document.getElementById('camp-error').textContent = data.campaign.last_error || '';
      document.getElementById('stat-total').textContent = data.stats.total_vendors;
      document.getElementById('stat-sent').textContent = data.stats.sent_count;
      document.getElementById('stat-rem').textContent = data.stats.remaining;
      document.getElementById('logs').innerHTML = data.logs.map(l =>
        `<div class="log-item"><strong>${l.party_name}</strong> (${l.phone}) <span class="label">${l.sent_at}</span><br/><span>${l.message}</span></div>`
      ).join('');
    }
    refresh();
    setInterval(refresh, 3000);
  </script>
</body>
</html>"""
