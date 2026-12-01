"""Argus: local tracker for gym, nutrition and body scans.

Run:  python app.py      then open http://localhost:8766
No packages needed (Python 3.9+ standard library only).

Everything is logged in the app. Food photos are read by Google Gemini when a
key is set in Settings. Optional: JSON files dropped into inbox/ are imported
every time the page loads or refreshes (it refreshes itself every 30 s).
"""
import base64
import json
import os
import socket
import sys
import time
from contextlib import contextmanager
import sqlite3
import webbrowser
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "data" / "training.db"
INBOX = ROOT / "inbox"
SEED = ROOT / "seed.json"
PLAN = ROOT / "plan.json"
PORT = 8766
GEMINI_MODEL = "gemini-3.5-flash"   # free tier; 2.5 is closed to new keys, 3.8 is often overloaded
GEMINI_URL = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"

SCHEMA = """
CREATE TABLE IF NOT EXISTS workouts (
  id TEXT PRIMARY KEY, title TEXT, routine_id TEXT,
  start_time TEXT, end_time TEXT, local_date TEXT, description TEXT);
CREATE TABLE IF NOT EXISTS sets (
  workout_id TEXT, ex_index INTEGER, exercise TEXT, template_id TEXT,
  set_index INTEGER, type TEXT, weight_kg REAL, reps INTEGER);
CREATE TABLE IF NOT EXISTS routines (id TEXT PRIMARY KEY, title TEXT, json TEXT);
CREATE TABLE IF NOT EXISTS food (
  id INTEGER PRIMARY KEY, date TEXT, time TEXT, item TEXT, kcal REAL, protein REAL);
CREATE TABLE IF NOT EXISTS water (id INTEGER PRIMARY KEY, date TEXT, time TEXT, ml INTEGER);
CREATE TABLE IF NOT EXISTS body (
  id INTEGER PRIMARY KEY, date TEXT, weight REAL, smm REAL, pbf REAL,
  fat_mass REAL, vfa REAL, notes TEXT);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS meals (id INTEGER PRIMARY KEY, name TEXT UNIQUE COLLATE NOCASE, kcal REAL, protein REAL);
"""

TABLE_FIELDS = {
    "food": ["date", "time", "item", "kcal", "protein"],
    "water": ["date", "time", "ml"],
    "body": ["date", "weight", "smm", "pbf", "fat_mass", "vfa", "notes"],
}


def migrate(conn):
    """Bring an older database up to the current schema."""
    if "description" not in [r[1] for r in conn.execute("PRAGMA table_info(workouts)")]:
        conn.execute("ALTER TABLE workouts ADD COLUMN description TEXT")
    # ext_id = id of an inbox entry, so re-importing a file never duplicates it
    for table in TABLE_FIELDS:
        cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
        if "ext_id" not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN ext_id TEXT")
        conn.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS {table}_ext ON {table}(ext_id)")


@contextmanager
def connect():
    """One connection per use: commits on success, rolls back on error, always closes."""
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def rows(conn, sql, args=()):
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def init_db():
    DB_PATH.parent.mkdir(exist_ok=True)
    INBOX.mkdir(exist_ok=True)
    with connect() as conn:
        conn.executescript(SCHEMA)
        migrate(conn)
        if conn.execute("SELECT COUNT(*) FROM settings").fetchone()[0] == 0:
            seed(conn)


def seed(conn):
    data = json.loads(SEED.read_text(encoding="utf-8"))
    for key, value in data["settings"].items():
        conn.execute("INSERT INTO settings VALUES (?, ?)", (key, json.dumps(value)))
    for table, fields in TABLE_FIELDS.items():
        for rec in data.get(table, []):
            insert(conn, table, rec)


def insert(conn, table, rec, ext_id=None):
    fields = TABLE_FIELDS[table] + ["ext_id"]
    rec = {**rec, "ext_id": ext_id}
    missing = [f for f in ("date",) if not rec.get(f)]
    if missing:
        raise ValueError(f"{table}: missing {missing}")
    conn.execute(
        f"INSERT OR IGNORE INTO {table} ({', '.join(fields)}) VALUES ({', '.join('?' * len(fields))})",
        [rec.get(f) for f in fields],
    )


def local_date(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone().date().isoformat()


_imported = {}  # file name -> mtime already imported by this process


def import_inbox():
    """Import new or changed JSON files in inbox/. Safe to repeat: workouts/routines are
    upserted by id; food/water/body entries are skipped once their ext_id exists."""
    counts = {"workouts": 0, "routines": 0}
    with connect() as conn:
        for path in sorted(INBOX.glob("*.json")):
            mtime = path.stat().st_mtime
            if _imported.get(path.name) == mtime:
                continue
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except ValueError as e:
                raise ValueError(f"inbox/{path.name} is not valid JSON: {e}") from e
            for w in doc.get("workouts", []):
                conn.execute("DELETE FROM sets WHERE workout_id = ?", (w["id"],))
                conn.execute(
                    "INSERT OR REPLACE INTO workouts (id, title, routine_id, start_time, end_time, local_date, description) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (w["id"], w["title"], w.get("routine_id"), w["start_time"],
                     w["end_time"], local_date(w["start_time"]), w.get("description") or None),
                )
                for ei, ex in enumerate(w["exercises"]):
                    for si, s in enumerate(ex["sets"]):
                        conn.execute(
                            "INSERT INTO sets VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                            (w["id"], ei, ex["title"], ex.get("exercise_template_id"),
                             si, s.get("type"), s.get("weight_kg"), s.get("reps")),
                        )
                counts["workouts"] += 1
            for r in doc.get("routines", []):
                conn.execute("INSERT OR REPLACE INTO routines VALUES (?, ?, ?)",
                             (r["id"], r["title"], json.dumps(r)))
                counts["routines"] += 1
            for table in TABLE_FIELDS:
                for rec in doc.get(table, []):
                    insert(conn, table, rec, ext_id=rec["ext_id"])
            _imported[path.name] = mtime
    return counts


# ---------- validation for things edited in the app ----------
KINDS = {"gym", "class", "other"}
SETTING_TYPES = {"name": str, "kcal_target": (int, float), "protein_target": (int, float), "water_target_ml": (int, float),
                 "weight_step": (int, float), "rest_seconds": int, "gemini_api_key": str}
SETTING_DEFAULTS = {"weight_step": 2.5, "rest_seconds": 120}
SECRET_SETTINGS = {"gemini_api_key"}   # never sent to the browser


# ---------- food photos and descriptions -> Gemini ----------
FOOD_SCHEMA = {
    "type": "OBJECT",
    "properties": {"items": {"type": "ARRAY", "items": {
        "type": "OBJECT",
        "properties": {
            "name": {"type": "STRING"},
            "servings": {"type": "NUMBER"},
            "kcal": {"type": "NUMBER"},
            "protein_g": {"type": "NUMBER"},
            "saved_meal": {"type": "STRING"},
        },
        "required": ["name", "servings", "kcal", "protein_g", "saved_meal"],
    }}},
    "required": ["items"],
}


def gemini_food(key, text, image_b64, meals):
    """Ask Gemini what food is in a photo or description. Only the food goes to Google."""
    saved = "; ".join(m["name"] for m in meals) or "none"
    prompt = (
        "List every food and drink in this meal as separate items. For each, give servings "
        "(1 = one normal portion) and the total kcal and protein in grams for the amount shown. "
        "Assume Singapore portion sizes and hawker cooking (include the oil) when relevant. "
        f"The user's saved meals are: {saved}. If an item is one of these, set saved_meal to that exact "
        "name, otherwise set saved_meal to an empty string."
        + (f"\nThe user says: {text}" if text else "")
    )
    parts = [{"text": prompt}]
    if image_b64:
        base64.b64decode(image_b64, validate=True)   # fail here, not inside Google, on a broken upload
        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": image_b64}})
    body = {"contents": [{"parts": parts}],
            "generationConfig": {"response_mime_type": "application/json", "response_schema": FOOD_SCHEMA}}
    req = Request(GEMINI_URL, data=json.dumps(body).encode(), method="POST",
                  headers={"Content-Type": "application/json", "x-goog-api-key": key})
    try:
        with urlopen(req, timeout=60) as res:
            reply = json.loads(res.read())
    except HTTPError as e:
        detail = json.loads(e.read() or b"{}").get("error", {}).get("message", e.reason)
        raise ValueError(f"Gemini refused the request ({e.code}): {detail}") from e
    except URLError as e:
        raise ValueError(f"Can't reach Gemini. Check the internet connection. ({e.reason})") from e
    cand = (reply.get("candidates") or [{}])[0]
    if "content" not in cand:
        why = cand.get("finishReason") or reply.get("promptFeedback", {}).get("blockReason") or "no reason given"
        raise ValueError(f"Gemini gave no answer ({why}). Try another photo or describe the food.")
    out = "".join(p.get("text", "") for p in cand["content"]["parts"] if not p.get("thought"))
    by_name = {m["name"].lower(): m for m in meals}
    items = []
    for it in json.loads(out)["items"]:
        m = by_name.get(it["saved_meal"].strip().lower())
        n = max(float(it["servings"]), 0)
        items.append({"item": m["name"] if m else it["name"], "servings": n,
                      "kcal": round(m["kcal"] * n if m else it["kcal"]),
                      "protein": round(m["protein"] * n if m else it["protein_g"], 1),
                      "source": "saved" if m else "estimate"})
    return items


def whole_reps(v):
    n = float(v)
    if n < 0 or n != int(n):
        raise ValueError(f"reps must be a whole number, got {v!r}")
    return int(n)


def check_block(b):
    day, start, end, title, note, kind = b
    if not (isinstance(day, int) and 0 <= day <= 6):
        raise ValueError(f"day must be 0 (Mon) to 6 (Sun), got {day!r}")
    if not (0 <= start < end <= 24):
        raise ValueError(f"'{title}': start must be before end, within 00:00–24:00")
    if not str(title).strip():
        raise ValueError("every block needs a title")
    if kind not in KINDS:
        raise ValueError(f"'{title}': kind must be gym, class or other, got {kind!r}")
    return [day, float(start), float(end), str(title).strip(), str(note or "").strip(), kind]


def save_blocks(blocks):
    plan = json.loads(PLAN.read_text(encoding="utf-8"))
    plan["layouts"] = [{"name": "Weekly timetable", "from": "2000-01-01",
                        "blocks": sorted((check_block(b) for b in blocks), key=lambda b: (b[0], b[1]))}]
    tmp = PLAN.with_suffix(".tmp")
    tmp.write_text(json.dumps(plan, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, PLAN)   # never leave a half-written plan.json


def load_plan():
    """plan.json plus the gym rotation, which comes from the timetable's gym blocks."""
    plan = json.loads(PLAN.read_text(encoding="utf-8"))
    rotation = {}
    for b in plan["layouts"][-1]["blocks"]:
        if b[5] == "gym":
            rotation.setdefault(str(b[0]), b[3])
    plan["rotation"] = rotation
    return plan


def settings(conn):
    return {**SETTING_DEFAULTS, **{r["key"]: json.loads(r["value"]) for r in rows(conn, "SELECT * FROM settings")}}


def daily_nutrition(conn, end, days):
    out = []
    for i in range(days - 1, -1, -1):
        d = (end - timedelta(days=i)).isoformat()
        f = conn.execute(
            "SELECT COALESCE(SUM(kcal),0), COALESCE(SUM(protein),0) FROM food WHERE date = ?", (d,)
        ).fetchone()
        w = conn.execute("SELECT COALESCE(SUM(ml),0) FROM water WHERE date = ?", (d,)).fetchone()
        out.append({"date": d, "kcal": f[0], "protein": f[1], "water_ml": w[0]})
    return out


def workouts(conn):
    ws = rows(conn, "SELECT * FROM workouts ORDER BY start_time DESC LIMIT 100")
    for w in ws:
        w["sets"] = rows(
            conn, "SELECT exercise, template_id, set_index, type, weight_kg, reps FROM sets "
                  "WHERE workout_id = ? ORDER BY ex_index, set_index", (w["id"],))
    return ws


def state(day):
    import_inbox()
    with connect() as conn:
        cfg = settings(conn)
        public = {k: v for k, v in cfg.items() if k not in SECRET_SETTINGS}
        return {
            "date": day.isoformat(),
            "settings": {**public, "gemini_ready": bool(cfg.get("gemini_api_key"))},
            "meals": rows(conn, "SELECT * FROM meals ORDER BY name"),
            "plan": load_plan(),
            "food": rows(conn, "SELECT * FROM food WHERE date = ? ORDER BY time", (day.isoformat(),)),
            "water": rows(conn, "SELECT * FROM water WHERE date = ? ORDER BY time", (day.isoformat(),)),
            "nutrition_days": daily_nutrition(conn, day, 14),
            "body": rows(conn, "SELECT * FROM body ORDER BY date DESC, id DESC"),
            "workouts": workouts(conn),
            "routines": [json.loads(r["json"]) for r in rows(conn, "SELECT json FROM routines ORDER BY title")],
        }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        try:
            self.route_get(urlparse(self.path))
        except (OSError, KeyError, ValueError, TypeError, sqlite3.Error) as e:
            self.send_json({"error": f"{type(e).__name__}: {e}"}, 500)

    def route_get(self, url):
        if url.path == "/api/state":
            q = parse_qs(url.query)
            day = date.fromisoformat(q["date"][0]) if "date" in q else date.today()
            return self.send_json(state(day))
        if url.path in ("/", "/index.html"):
            body = (ROOT / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            return self.wfile.write(body)
        self.send_json({"error": "not found"}, 404)

    def do_POST(self):
        url = urlparse(self.path)
        if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
            return self.send_json({"error": "requests must be JSON"}, 415)
        try:
            length = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(length) or b"{}")
            if url.path == "/api/add":
                table = payload["table"]
                if table not in TABLE_FIELDS:
                    raise ValueError(f"unknown table {table}")
                with connect() as conn:
                    insert(conn, table, payload["record"])
                return self.send_json({"ok": True})
            if url.path == "/api/delete":
                table = payload["table"]
                if table not in TABLE_FIELDS:
                    raise ValueError(f"unknown table {table}")
                with connect() as conn:
                    conn.execute(f"DELETE FROM {table} WHERE id = ?", (payload["id"],))
                return self.send_json({"ok": True})
            if url.path == "/api/settings":
                for key, value in payload.items():
                    if key not in SETTING_TYPES or isinstance(value, bool) or not isinstance(value, SETTING_TYPES[key]):
                        raise ValueError(f"bad setting {key}={value!r}")
                    if not isinstance(value, str) and value <= 0:
                        raise ValueError(f"{key} must be more than 0")
                with connect() as conn:
                    for key, value in payload.items():
                        conn.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, json.dumps(value)))
                return self.send_json({"ok": True})
            if url.path == "/api/plan":
                save_blocks(payload["blocks"])
                return self.send_json({"ok": True})
            if url.path == "/api/routine":
                r = payload["routine"]
                title = r["title"].strip()
                exercises = [{"title": e["title"].strip(), "sets": [{"weight_kg": float(s["weight_kg"])} for s in e["sets"]],
                              **({"notes": e["notes"]} if e.get("notes") else {})}
                             for e in r["exercises"] if e["title"].strip()]
                if not title or not exercises or any(not e["sets"] for e in exercises):
                    raise ValueError("a routine needs a name and at least one exercise with sets")
                rid = r.get("id") or f"r-{time.time_ns()}"
                with connect() as conn:
                    clash = conn.execute("SELECT id FROM routines WHERE title = ? AND id != ?", (title, rid)).fetchone()
                    if clash:
                        raise ValueError(f"there is already a routine called {title}")
                    conn.execute("INSERT OR REPLACE INTO routines VALUES (?, ?, ?)",
                                 (rid, title, json.dumps({"id": rid, "title": title, "exercises": exercises})))
                return self.send_json({"ok": True, "id": rid})
            if url.path == "/api/delete_routine":
                with connect() as conn:
                    conn.execute("DELETE FROM routines WHERE id = ?", (payload["id"],))
                return self.send_json({"ok": True})
            if url.path == "/api/workout":
                w = payload["workout"]
                day = date.fromisoformat(w["date"]).isoformat()
                sets = [(ei, e["title"], si, float(s["weight_kg"]), whole_reps(s["reps"]))
                        for ei, e in enumerate(w["exercises"]) for si, s in enumerate(e["sets"])
                        if s.get("reps") not in (None, "")]
                if not w["title"].strip() or not sets:
                    raise ValueError("a workout needs a name and at least one set with reps")
                now = f"{day}T{datetime.now().strftime('%H:%M:%S')}"
                start, end = w.get("start_time") or now, w.get("end_time") or now   # live sessions send both
                if datetime.fromisoformat(end) < datetime.fromisoformat(start):
                    raise ValueError("a workout can't end before it starts")
                wid = f"m-{time.time_ns()}"
                with connect() as conn:
                    conn.execute("INSERT INTO workouts (id, title, routine_id, start_time, end_time, local_date, description) "
                                 "VALUES (?, ?, ?, ?, ?, ?, ?)",
                                 (wid, w["title"].strip(), w.get("routine_id"), start, end, day, (w.get("note") or "").strip() or None))
                    conn.executemany("INSERT INTO sets VALUES (?, ?, ?, NULL, ?, 'normal', ?, ?)",
                                     [(wid, ei, t, si, kg, reps) for ei, t, si, kg, reps in sets])
                return self.send_json({"ok": True})
            if url.path == "/api/meal":
                m = payload["meal"]
                name, kcal, protein = m["name"].strip(), float(m["kcal"]), float(m["protein"])
                if not name or kcal < 0 or protein < 0:
                    raise ValueError("a saved meal needs a name and kcal/protein of 0 or more")
                with connect() as conn:
                    conn.execute("INSERT INTO meals (name, kcal, protein) VALUES (?, ?, ?) "
                                 "ON CONFLICT(name) DO UPDATE SET kcal = excluded.kcal, protein = excluded.protein",
                                 (name, kcal, protein))
                return self.send_json({"ok": True})
            if url.path == "/api/delete_meal":
                with connect() as conn:
                    conn.execute("DELETE FROM meals WHERE id = ?", (payload["id"],))
                return self.send_json({"ok": True})
            if url.path == "/api/food_ai":
                with connect() as conn:
                    key = settings(conn).get("gemini_api_key")
                    meals = rows(conn, "SELECT * FROM meals")
                if not key:
                    raise ValueError("add your Gemini API key in Settings first")
                if not (payload.get("text") or "").strip() and not payload.get("image"):
                    raise ValueError("send a photo or a description")
                return self.send_json({"items": gemini_food(key, (payload.get("text") or "").strip(), payload.get("image"), meals)})
            if url.path == "/api/delete_workout":
                with connect() as conn:
                    conn.execute("DELETE FROM sets WHERE workout_id = ?", (payload["id"],))
                    conn.execute("DELETE FROM workouts WHERE id = ?", (payload["id"],))
                return self.send_json({"ok": True})
        except (KeyError, ValueError, TypeError, sqlite3.Error) as e:
            return self.send_json({"error": f"{type(e).__name__}: {e}"}, 400)
        self.send_json({"error": "not found"}, 404)


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "your-pc-ip"
    finally:
        s.close()


class Server(ThreadingHTTPServer):
    # Windows lets two processes share a port when SO_REUSEADDR is set, so a second
    # copy would start silently while the browser keeps talking to the old one.
    allow_reuse_address = sys.platform != "win32"
    daemon_threads = True


if __name__ == "__main__":
    try:
        server = Server(("0.0.0.0", PORT), Handler)
    except OSError:
        raise SystemExit(f"Port {PORT} is busy: an older Argus window is still running.\n"
                         "Close every Argus / python window, then start this again.")
    init_db()
    print(f"Argus running:  http://localhost:{PORT}")
    print(f"On your phone (same Wi-Fi):  http://{lan_ip()}:{PORT}")
    print("Close this window to stop.")
    webbrowser.open(f"http://localhost:{PORT}")
    server.serve_forever()
