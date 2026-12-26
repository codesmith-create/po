import json
import os
import queue
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from flask import Flask, Response, jsonify, request, send_from_directory, stream_with_context
from flask_cors import CORS
from werkzeug.exceptions import HTTPException
from werkzeug.security import check_password_hash, generate_password_hash

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("DATABASE_PATH", os.path.join(BASE_DIR, "aether.db"))
DB_DIR = os.path.dirname(os.path.abspath(DB_PATH))
if DB_DIR:
    os.makedirs(DB_DIR, exist_ok=True)

app = Flask(__name__, static_folder=BASE_DIR)
CORS(
    app,
    resources={r"/*": {"origins": "*"}},
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "Accept"],
)

ALLOWED_MEDIA = {
    "ld.mp3", "pw.mp3", "be.mp3", "be.mp4", "be.png", "be.jpg",
    "upw.mp3", "upr.mp3", "admin.mp3", "let.mp3",
    "upr.mp4", "upr.png", "upr.jpg", "upw.mp4", "upw.png", "upw.jpg",
}
MEDIA_EXTS = (".mp4", ".webm", ".mp3", ".wav", ".ogg", ".png", ".jpg", ".jpeg", ".webp")
VISITOR_STALE_SECONDS = 45


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def get_client_ip():
    return request.headers.get("X-Forwarded-For", request.remote_addr or "Unknown").split(",")[0].strip()


def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 15000;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    return conn


@contextmanager
def db_conn():
    conn = get_db()
    try:
        yield conn
    finally:
        conn.close()


def init_db():
    last_err = None
    for attempt in range(5):
        try:
            with db_conn() as conn:
                conn.execute("PRAGMA journal_mode = WAL;")
                cur = conn.cursor()
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS users (
                        id TEXT PRIMARY KEY,
                        name TEXT NOT NULL,
                        email TEXT UNIQUE NOT NULL,
                        password_hash TEXT NOT NULL,
                        role TEXT NOT NULL DEFAULT 'Member',
                        status TEXT NOT NULL DEFAULT 'Offline',
                        last_app TEXT DEFAULT 'Aether Login',
                        last_seen TEXT,
                        pw_updated TEXT,
                        visits INTEGER DEFAULT 0
                    )
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS visitors (
                        id TEXT PRIMARY KEY,
                        name TEXT NOT NULL,
                        email TEXT,
                        app TEXT DEFAULT 'Aether Login',
                        page TEXT DEFAULT '/login',
                        ip TEXT,
                        location TEXT,
                        device TEXT,
                        status TEXT DEFAULT 'online',
                        arrived_at TEXT,
                        left_at TEXT,
                        last_beat INTEGER
                    )
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS audit_logs (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        severity TEXT NOT NULL,
                        action TEXT NOT NULL,
                        target TEXT,
                        detail TEXT,
                        actor TEXT DEFAULT 'System',
                        created_at TEXT NOT NULL
                    )
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS user_activities (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id TEXT,
                        user_name TEXT,
                        user_email TEXT,
                        event_type TEXT NOT NULL,
                        app TEXT DEFAULT 'Aether Portal',
                        page TEXT DEFAULT '/',
                        detail TEXT,
                        ip TEXT,
                        device TEXT,
                        created_at TEXT NOT NULL
                    )
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS site_settings (
                        key TEXT PRIMARY KEY,
                        value_json TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS game_scores (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_email TEXT,
                        user_name TEXT,
                        game_app TEXT NOT NULL,
                        game_title TEXT NOT NULL,
                        score_text TEXT,
                        score_num REAL DEFAULT 0,
                        created_at TEXT NOT NULL
                    )
                """)
                # Seed default Admin (Aa / 11) and Demo Member (user@aether.app / demo123)
                if not cur.execute("SELECT 1 FROM users WHERE lower(email) = lower(?)", ("Aa",)).fetchone():
                    cur.execute(
                        "INSERT OR IGNORE INTO users (id, name, email, password_hash, role, status, last_app, last_seen, pw_updated, visits) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        ("u_admin", "Super Admin", "Aa", generate_password_hash("11"), "Admin", "Offline", "Admin Dashboard", now_iso(), "Default", 0),
                    )
                if not cur.execute("SELECT 1 FROM users WHERE lower(email) = lower(?)", ("user@aether.app",)).fetchone():
                    cur.execute(
                        "INSERT OR IGNORE INTO users (id, name, email, password_hash, role, status, last_app, last_seen, pw_updated, visits) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        ("u_demo", "Demo Member", "user@aether.app", generate_password_hash("demo123"), "Member", "Offline", "Aether Login", now_iso(), "Default", 0),
                    )
                conn.commit()
            return
        except sqlite3.OperationalError as e:
            last_err = e
            if "locked" in str(e).lower() and attempt < 4:
                time.sleep(0.2 * (attempt + 1))
                continue
            raise
    if last_err:
        raise last_err


def add_log(severity, action, target, detail, actor="Super Admin"):
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO audit_logs (severity, action, target, detail, actor, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (severity, action, target, detail, actor, now_iso()),
        )
        conn.commit()
    broadcast_refresh("logs")


def add_activity(event_type, user_name="Guest", user_email="guest", app_name="Aether Portal", page="/", detail="", device="", user_id=None, ip=None):
    ip_val = ip or get_client_ip()
    iso = now_iso()
    with db_conn() as conn:
        if not user_id and user_email and user_email.lower() != "guest":
            row = conn.execute("SELECT id FROM users WHERE lower(email) = lower(?)", (user_email,)).fetchone()
            if row:
                user_id = row["id"]
        conn.execute(
            """INSERT INTO user_activities
               (user_id, user_name, user_email, event_type, app, page, detail, ip, device, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (user_id, user_name, user_email, event_type, app_name, page, detail, ip_val, device or "Browser", iso),
        )
        if user_id:
            conn.execute(
                "UPDATE users SET last_app = ?, last_seen = ? WHERE id = ?",
                (app_name, iso, user_id),
            )
        conn.commit()
    broadcast_refresh("activity")


@app.errorhandler(HTTPException)
def handle_http_exception(err):
    if request.path.startswith("/api/"):
        return jsonify({"error": err.description or err.name, "status": err.code}), err.code
    return err


@app.errorhandler(Exception)
def handle_unexpected_exception(err):
    if request.path.startswith("/api/"):
        app.logger.exception("Unhandled API error on %s", request.path)
        return jsonify({"error": "Internal server error."}), 500
    raise err


init_db()


def list_mounted_sites():
    return [
        {"name": "Aether Login Portal", "path": "/"},
        {"name": "PokoPlay", "path": "/pokoplay"},
        {"name": "Doodle Strike 3D", "path": "/doodle"},
        {"name": "PulseAdmin Control Center", "path": "/admin"},
    ]


@app.route("/favicon.ico")
def favicon():
    full = os.path.join(BASE_DIR, "favicon.ico")
    if os.path.isfile(full):
        return send_from_directory(BASE_DIR, "favicon.ico")
    return "", 204


@app.route("/")
@app.route("/login")
@app.route("/hub")
@app.route("/pokoplay")
@app.route("/doodle")
@app.route("/admin")
def serve_index():
    return send_from_directory(BASE_DIR, "index.html")


@app.route("/<media_file>")
def serve_media(media_file):
    if media_file != os.path.basename(media_file) or ".." in media_file:
        return jsonify({"error": "Not found"}), 404
    low = media_file.lower()
    if low in ALLOWED_MEDIA or low.endswith(MEDIA_EXTS):
        full = os.path.join(BASE_DIR, media_file)
        if os.path.isfile(full):
            return send_from_directory(BASE_DIR, media_file)
    return jsonify({"error": "Not found"}), 404


@app.route("/sites")
@app.route("/api/sites")
def api_sites():
    return jsonify({"sites": list_mounted_sites()})


@app.route("/health")
@app.route("/api/status")
def health():
    public_url = os.environ.get("PUBLIC_URL") or request.host_url.rstrip("/")
    return jsonify({
        "status": "ok",
        "server": "aether-pulseadmin",
        "url": public_url,
        "time": now_iso(),
        "sites": list_mounted_sites(),
    })


# ---- AUTH ----
@app.route("/api/auth/register", methods=["POST"])
def register():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""
    if not name or not email or len(password) < 4:
        return jsonify({"error": "Name, email, and password (min 4 chars) are required."}), 400

    uid = f"u_{int(time.time() * 1000)}"
    with db_conn() as conn:
        if conn.execute("SELECT 1 FROM users WHERE lower(email) = lower(?)", (email,)).fetchone():
            return jsonify({"error": "An account with that email already exists."}), 409
        try:
            conn.execute(
                "INSERT INTO users (id, name, email, password_hash, role, status, last_app, last_seen, pw_updated, visits) VALUES (?, ?, ?, ?, 'Member', 'Online', 'User Hub', ?, 'Just now', 1)",
                (uid, name, email, generate_password_hash(password), now_iso()),
            )
            conn.commit()
        except sqlite3.IntegrityError:
            return jsonify({"error": "An account with that email already exists."}), 409
    add_log("info", "USER_REGISTERED", name, f"Registered via API ({email})", "Portal")
    add_activity("REGISTER", name, email, "User Hub", "/hub", f"Created account ({email})", data.get("device", "Browser"), user_id=uid)
    broadcast_refresh("users")
    return jsonify({"id": uid, "name": name, "email": email, "role": "Member"}), 201


@app.route("/api/auth/login", methods=["POST"])
def login():
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or data.get("username") or "").strip()
    password = data.get("password") or ""
    device = data.get("device") or "Browser"

    if not email or not password:
        return jsonify({"error": "Username/email and password are required.", "reason": "BLANK_CREDENTIALS"}), 400

    with db_conn() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE lower(email) = lower(?) OR lower(name) = lower(?)",
            (email, email),
        ).fetchone()
        if not row:
            log_event = ("not_found", None)
        elif not check_password_hash(row["password_hash"], password):
            log_event = ("wrong_pw", dict(row))
        elif row["status"] == "Suspended":
            log_event = ("suspended", dict(row))
        else:
            app_label = "Admin Dashboard" if row["role"] == "Admin" else "User Hub"
            conn.execute(
                "UPDATE users SET status = 'Online', last_app = ?, last_seen = ?, visits = visits + 1 WHERE id = ?",
                (app_label, now_iso(), row["id"]),
            )
            conn.commit()
            log_event = ("ok", dict(row), app_label)

    kind = log_event[0]
    if kind == "not_found":
        add_log("warning", "FAILED_LOGIN", email, "Unknown username/email", "Portal")
        add_activity("FAILED_LOGIN", email, email, "Aether Login", "/login", "Wrong username or email", device)
        return jsonify({"error": "Invalid credentials.", "reason": "WRONG_USERNAME"}), 401
    if kind == "wrong_pw":
        user = log_event[1]
        add_log("warning", "FAILED_LOGIN", user["name"], "Wrong password (username matched)", "Portal")
        add_activity("FAILED_LOGIN", user["name"], user["email"], "Aether Login", "/login", "Right username, wrong password", device, user_id=user["id"])
        return jsonify({"error": "Wrong password.", "reason": "WRONG_PASSWORD"}), 401
    if kind == "suspended":
        user = log_event[1]
        add_activity("BLOCKED_LOGIN", user["name"], user["email"], "Aether Login", "/login", "Suspended account attempted login", device, user_id=user["id"])
        return jsonify({"error": "Account is suspended."}), 403

    user, app_label = log_event[1], log_event[2]
    add_log("info", "USER_LOGIN", user["name"], f"Signed in ({user['role']})", user["name"])
    add_activity("LOGIN", user["name"], user["email"], app_label, "/admin" if user["role"] == "Admin" else "/hub", f"Signed in successfully ({user['role']})", device, user_id=user["id"])
    broadcast_refresh("users")
    return jsonify({"id": user["id"], "name": user["name"], "email": user["email"], "role": user["role"]})


@app.route("/api/auth/logout", methods=["POST"])
def logout():
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip()
    name = (data.get("name") or email or "User").strip()
    device = data.get("device") or "Browser"
    uid = None
    if email:
        with db_conn() as conn:
            row = conn.execute(
                "SELECT id, name, email FROM users WHERE lower(email) = lower(?) OR lower(name) = lower(?)",
                (email, name),
            ).fetchone()
            if row:
                conn.execute(
                    "UPDATE users SET status = 'Offline', last_seen = ? WHERE id = ?",
                    (now_iso(), row["id"]),
                )
                conn.commit()
                name = row["name"]
                email = row["email"]
                uid = row["id"]
    add_log("info", "USER_LOGOUT", name, f"Signed out ({email})", name)
    add_activity("LOGOUT", name, email or "guest", "Aether Login", "/login", "Pressed Logout", device, user_id=uid)
    broadcast_refresh("users")
    return jsonify({"ok": True})


# ---- USERS ----
@app.route("/api/users", methods=["GET"])
def list_users():
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT id, name, email, role, status, last_app AS app, last_seen AS lastSeen, pw_updated AS pwUpdated, visits FROM users ORDER BY last_seen DESC"
        ).fetchall()
    return jsonify([dict(r) for r in rows])


@app.route("/api/users", methods=["POST"])
def create_user():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    email = (data.get("email") or "").strip()
    role = data.get("role") or "Member"
    password = data.get("password") or "Temp123!"
    if not name or not email:
        return jsonify({"error": "Name and email are required."}), 400
    uid = f"u_{int(time.time() * 1000)}"
    with db_conn() as conn:
        if conn.execute("SELECT 1 FROM users WHERE lower(email) = lower(?)", (email,)).fetchone():
            return jsonify({"error": "Email already exists."}), 409
        try:
            conn.execute(
                "INSERT INTO users (id, name, email, password_hash, role, status, last_app, last_seen, pw_updated, visits) VALUES (?, ?, ?, ?, ?, 'Offline', 'Aether Login', ?, 'Just now', 0)",
                (uid, name, email, generate_password_hash(password), role, now_iso()),
            )
            conn.commit()
        except sqlite3.IntegrityError:
            return jsonify({"error": "Email already exists."}), 409
    add_log("info", "USER_CREATED", name, f"Created {role} account ({email})")
    add_activity("USER_CREATED", name, email, "Admin Dashboard", "/admin", f"Created by Admin ({role})", user_id=uid)
    broadcast_refresh("users")
    return jsonify({"id": uid, "name": name, "email": email, "role": role}), 201


@app.route("/api/users/<uid>", methods=["PUT", "PATCH"])
def update_user(uid):
    data = request.get_json(silent=True) or {}
    with db_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        if not row:
            return jsonify({"error": "User not found."}), 404
        name = (data.get("name") if "name" in data else row["name"]) or row["name"]
        email = (data.get("email") if "email" in data else row["email"]) or row["email"]
        role = data.get("role", row["role"])
        status = data.get("status", row["status"])
        dup = conn.execute(
            "SELECT 1 FROM users WHERE lower(email) = lower(?) AND id != ?",
            (email, uid),
        ).fetchone()
        if dup:
            return jsonify({"error": "Email already exists."}), 409
        conn.execute(
            "UPDATE users SET name=?, email=?, role=?, status=? WHERE id=?",
            (name, email, role, status, uid),
        )
        conn.commit()
    add_log("info", "USER_UPDATED", name, f"Updated role={role}, status={status}")
    add_activity("USER_UPDATED", name, email, "Admin Dashboard", "/admin", f"Role: {role}, Status: {status}", user_id=uid)
    broadcast_refresh("users")
    return jsonify({"id": uid, "name": name, "email": email, "role": role, "status": status})


@app.route("/api/users/<uid>/password", methods=["POST"])
def change_password(uid):
    data = request.get_json(silent=True) or {}
    new_pw = data.get("password") or ""
    if len(new_pw) < 4:
        return jsonify({"error": "Password must be at least 4 characters."}), 400
    with db_conn() as conn:
        row = conn.execute("SELECT name, email FROM users WHERE id = ?", (uid,)).fetchone()
        if not row:
            return jsonify({"error": "User not found."}), 404
        conn.execute("UPDATE users SET password_hash=?, pw_updated='Just now' WHERE id=?", (generate_password_hash(new_pw), uid))
        conn.commit()
    add_log("info", "PASSWORD_CHANGED", row["name"], "Password updated by admin")
    add_activity("PASSWORD_CHANGED", row["name"], row["email"], "Admin Dashboard", "/admin", "Password changed by admin", user_id=uid)
    broadcast_refresh("users")
    return jsonify({"ok": True, "id": uid})


@app.route("/api/users/<uid>", methods=["DELETE"])
def delete_user(uid):
    with db_conn() as conn:
        row = conn.execute("SELECT name, email FROM users WHERE id = ?", (uid,)).fetchone()
        if not row:
            return jsonify({"error": "User not found."}), 404
        conn.execute("DELETE FROM user_activities WHERE user_id = ? OR lower(user_email) = lower(?)", (uid, row["email"]))
        conn.execute("DELETE FROM visitors WHERE lower(email) = lower(?)", (row["email"],))
        conn.execute("DELETE FROM game_scores WHERE lower(user_email) = lower(?)", (row["email"],))
        conn.execute("DELETE FROM users WHERE id = ?", (uid,))
        conn.commit()
    add_log("critical", "USER_DELETED", row["name"], f"Permanently deleted user {uid} and all related records")
    for scope in ("users", "visitors", "activity", "scores"):
        broadcast_refresh(scope)
    return jsonify({"ok": True, "deleted": uid, "permanent": True})


@app.route("/api/visitors/<vid>", methods=["DELETE"])
def delete_visitor(vid):
    with db_conn() as conn:
        conn.execute("DELETE FROM visitors WHERE id = ?", (vid,))
        conn.commit()
    broadcast_refresh("visitors")
    return jsonify({"ok": True, "deleted": vid})


@app.route("/api/activity", methods=["DELETE"])
def clear_activity():
    with db_conn() as conn:
        conn.execute("DELETE FROM user_activities")
        conn.commit()
    broadcast_refresh("activity")
    return jsonify({"ok": True})


@app.route("/api/users/<uid>/activity", methods=["GET"])
def user_activity_detail(uid):
    with db_conn() as conn:
        user = conn.execute(
            "SELECT id, name, email, role, status, last_app AS app, last_seen AS lastSeen, pw_updated AS pwUpdated, visits FROM users WHERE id = ?",
            (uid,),
        ).fetchone()
        if not user:
            return jsonify({"error": "User not found."}), 404
        activities = conn.execute(
            "SELECT id, user_id AS userId, user_name AS userName, user_email AS userEmail, event_type AS eventType, app, page, detail, ip, device, created_at AS createdAt FROM user_activities WHERE user_id = ? OR lower(user_email) = lower(?) ORDER BY id DESC LIMIT 100",
            (uid, user["email"]),
        ).fetchall()
        scores = conn.execute(
            "SELECT id, game_app AS gameApp, game_title AS gameTitle, score_text AS scoreText, score_num AS scoreNum, created_at AS createdAt FROM game_scores WHERE lower(user_email) = lower(?) ORDER BY id DESC LIMIT 50",
            (user["email"],),
        ).fetchall()
        sessions = conn.execute(
            "SELECT id, app, page, ip, location, device, status, arrived_at AS arrivedAt, left_at AS leftAt FROM visitors WHERE lower(email) = lower(?) ORDER BY last_beat DESC LIMIT 20",
            (user["email"],),
        ).fetchall()
    return jsonify({
        "user": dict(user),
        "activities": [dict(a) for a in activities],
        "scores": [dict(s) for s in scores],
        "sessions": [dict(s) for s in sessions],
    })


# ---- LIVE VISITORS / PRESENCE ----
@app.route("/api/visitors", methods=["GET"])
def list_visitors():
    cutoff = int(time.time()) - VISITOR_STALE_SECONDS
    with db_conn() as conn:
        conn.execute(
            "UPDATE visitors SET status = 'left', left_at = ? WHERE status = 'online' AND last_beat < ?",
            (now_iso(), cutoff),
        )
        conn.commit()
        rows = conn.execute(
            "SELECT id, name, email, app, page, ip, location, device, status, arrived_at AS arrivedAt, left_at AS leftAt FROM visitors ORDER BY last_beat DESC LIMIT 100"
        ).fetchall()
    return jsonify([dict(r) for r in rows])


@app.route("/api/visitors", methods=["POST"])
def record_visitor():
    data = request.get_json(silent=True) or {}
    vid = str(data.get("id") or f"v_{int(time.time() * 1000)}")
    event = (data.get("event") or "join").lower()
    is_leave = event == "leave" or (data.get("status") or "").lower() == "left"
    ip = get_client_ip()
    ts_int = int(time.time())
    iso = now_iso()

    with db_conn() as conn:
        existing = conn.execute("SELECT id FROM visitors WHERE id = ?", (vid,)).fetchone()
        if existing:
            conn.execute(
                """UPDATE visitors
                   SET name=?, email=?, app=?, page=?, ip=?, location=?, device=?,
                       status=?, left_at=?, last_beat=?
                   WHERE id=?""",
                (
                    data.get("name", "Visitor"),
                    data.get("email", "guest"),
                    data.get("app", "Aether Login"),
                    data.get("page", "/"),
                    ip,
                    data.get("location", "Web"),
                    data.get("device", "Browser"),
                    "left" if is_leave else "online",
                    iso if is_leave else None,
                    ts_int,
                    vid,
                ),
            )
        else:
            conn.execute(
                """INSERT INTO visitors (id, name, email, app, page, ip, location, device, status, arrived_at, left_at, last_beat)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    vid,
                    data.get("name", "Visitor"),
                    data.get("email", "guest"),
                    data.get("app", "Aether Login"),
                    data.get("page", "/"),
                    ip,
                    data.get("location", "Web"),
                    data.get("device", "Browser"),
                    "left" if is_leave else "online",
                    iso,
                    iso if is_leave else None,
                    ts_int,
                ),
            )
        conn.commit()
    broadcast_refresh("visitors")
    return jsonify({"ok": True, "id": vid, "status": "left" if is_leave else "online"})


# ---- USER ACTIVITY MONITORING ----
@app.route("/api/activity", methods=["GET"])
def list_activity():
    email = (request.args.get("email") or "").strip()
    uid = (request.args.get("user_id") or "").strip()
    raw_limit = request.args.get("limit")
    try:
        limit = int(raw_limit) if raw_limit is not None and raw_limit != "" else 150
    except (TypeError, ValueError):
        limit = 150
    limit = max(1, min(limit, 300))

    with db_conn() as conn:
        if uid or email:
            rows = conn.execute(
                "SELECT id, user_id AS userId, user_name AS userName, user_email AS userEmail, event_type AS eventType, app, page, detail, ip, device, created_at AS createdAt FROM user_activities WHERE user_id = ? OR lower(user_email) = lower(?) ORDER BY id DESC LIMIT ?",
                (uid, email, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, user_id AS userId, user_name AS userName, user_email AS userEmail, event_type AS eventType, app, page, detail, ip, device, created_at AS createdAt FROM user_activities ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
    return jsonify([dict(r) for r in rows])


@app.route("/api/activity", methods=["POST"])
def post_activity():
    data = request.get_json(silent=True) or {}
    event_type = (data.get("eventType") or data.get("event") or "ACTION").upper()
    user_name = (data.get("userName") or data.get("name") or "Guest").strip()
    user_email = (data.get("userEmail") or data.get("email") or "guest").strip()
    app_name = (data.get("app") or "Aether Portal").strip()
    page = (data.get("page") or "/").strip()
    detail = (data.get("detail") or "").strip()
    device = (data.get("device") or "Browser").strip()
    add_activity(event_type, user_name, user_email, app_name, page, detail, device)
    return jsonify({"ok": True}), 201


# ---- GAMES SCORES / TELEMETRY ----
@app.route("/api/games/scores", methods=["GET"])
def list_game_scores():
    game_app = (request.args.get("app") or "").strip()
    with db_conn() as conn:
        if game_app:
            rows = conn.execute(
                "SELECT id, user_email AS userEmail, user_name AS userName, game_app AS gameApp, game_title AS gameTitle, score_text AS scoreText, score_num AS scoreNum, created_at AS createdAt FROM game_scores WHERE lower(game_app) = lower(?) ORDER BY score_num DESC, id DESC LIMIT 50",
                (game_app,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, user_email AS userEmail, user_name AS userName, game_app AS gameApp, game_title AS gameTitle, score_text AS scoreText, score_num AS scoreNum, created_at AS createdAt FROM game_scores ORDER BY id DESC LIMIT 100"
            ).fetchall()
    return jsonify([dict(r) for r in rows])


@app.route("/api/games/scores", methods=["POST"])
def save_game_score():
    data = request.get_json(silent=True) or {}
    user_email = (data.get("userEmail") or data.get("email") or "guest").strip()
    user_name = (data.get("userName") or data.get("name") or "Player").strip()
    game_app = (data.get("gameApp") or data.get("app") or "PokoPlay").strip()
    game_title = (data.get("gameTitle") or game_app).strip()
    score_text = str(data.get("scoreText") or data.get("score") or "0")
    try:
        score_num = float(data.get("scoreNum") or 0)
    except (TypeError, ValueError):
        score_num = 0.0
    iso = now_iso()
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO game_scores (user_email, user_name, game_app, game_title, score_text, score_num, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user_email, user_name, game_app, game_title, score_text, score_num, iso),
        )
        conn.commit()
    add_activity(
        "GAME_SCORE",
        user_name,
        user_email,
        game_app,
        "/" + game_app.lower().replace(" ", "-"),
        f"{game_title}: {score_text}",
        data.get("device", "Browser"),
    )
    broadcast_refresh("scores")
    return jsonify({"ok": True}), 201


# ---- REAL-TIME SITE SETTINGS & BRANDING ----
_settings_lock = threading.Lock()
_settings_subscribers = []

DEFAULT_SYSTEM_SETTINGS = {
    "maintenance": False,
    "strongPw": True,
    "require2FA": True,
    "timeoutMins": 30,
    "retentionDays": 90,
}


def load_site_settings():
    result = {
        "system": dict(DEFAULT_SYSTEM_SETTINGS),
        "branding": None,
        "blockedIps": [],
        "updatedAt": now_iso(),
    }
    latest_ts = ""
    with db_conn() as conn:
        rows = conn.execute("SELECT key, value_json, updated_at FROM site_settings").fetchall()
    for r in rows:
        try:
            val = json.loads(r["value_json"])
        except (TypeError, ValueError):
            continue
        if r["key"] == "system" and isinstance(val, dict):
            merged = dict(DEFAULT_SYSTEM_SETTINGS)
            merged.update(val)
            result["system"] = merged
        elif r["key"] == "branding" and (isinstance(val, dict) or val is None):
            result["branding"] = val
        elif r["key"] == "blockedIps" and isinstance(val, list):
            result["blockedIps"] = val
        if r["updated_at"] and r["updated_at"] > latest_ts:
            latest_ts = r["updated_at"]
    if latest_ts:
        result["updatedAt"] = latest_ts
    return result


def _publish_sse(msg):
    with _settings_lock:
        dead = []
        for q in _settings_subscribers:
            try:
                q.put_nowait(msg)
            except queue.Full:
                dead.append(q)
        for q in dead:
            try:
                _settings_subscribers.remove(q)
            except ValueError:
                pass


def broadcast_settings(payload):
    _publish_sse(f"data: {json.dumps(payload)}\n\n")


def broadcast_refresh(scope):
    _publish_sse(f"event: refresh\ndata: {json.dumps({'scope': scope, 'time': now_iso()})}\n\n")


@app.route("/api/settings", methods=["GET"])
def get_site_settings():
    return jsonify(load_site_settings())


@app.route("/api/settings", methods=["PUT", "POST", "PATCH"])
def update_site_settings():
    data = request.get_json(silent=True) or {}
    current = load_site_settings()
    iso = now_iso()
    changed = []
    with db_conn() as conn:
        if "system" in data and isinstance(data["system"], dict):
            merged_sys = dict(current["system"])
            for k in ("maintenance", "strongPw", "require2FA", "timeoutMins", "retentionDays"):
                if k in data["system"]:
                    merged_sys[k] = data["system"][k]
            conn.execute(
                "INSERT INTO site_settings (key, value_json, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
                ("system", json.dumps(merged_sys), iso),
            )
            changed.append(f"system(maintenance={merged_sys.get('maintenance')})")
        if "branding" in data:
            brand_val = data["branding"]
            if brand_val is None or isinstance(brand_val, dict):
                conn.execute(
                    "INSERT INTO site_settings (key, value_json, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
                    ("branding", json.dumps(brand_val), iso),
                )
                changed.append("branding")
        if "blockedIps" in data and isinstance(data["blockedIps"], list):
            conn.execute(
                "INSERT INTO site_settings (key, value_json, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
                ("blockedIps", json.dumps(data["blockedIps"]), iso),
            )
            changed.append(f"blockedIps({len(data['blockedIps'])})")
        conn.commit()

    payload = load_site_settings()
    if changed:
        add_log("info", "SETTINGS_UPDATED", "Global", f"Live updated: {', '.join(changed)}")
        broadcast_settings(payload)
    return jsonify(payload)


@app.route("/api/events/stream", methods=["GET"])
@app.route("/api/settings/stream", methods=["GET"])
def stream_site_settings():
    sub_q = queue.Queue(maxsize=20)
    with _settings_lock:
        _settings_subscribers.append(sub_q)

    def event_stream():
        try:
            initial = load_site_settings()
            yield f"data: {json.dumps(initial)}\n\n"
            while True:
                try:
                    msg = sub_q.get(timeout=20)
                    yield msg
                except queue.Empty:
                    yield ": keepalive\n\n"
        finally:
            with _settings_lock:
                try:
                    _settings_subscribers.remove(sub_q)
                except ValueError:
                    pass

    return Response(
        stream_with_context(event_stream()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.route("/api/logs", methods=["GET"])
def list_logs():
    with db_conn() as conn:
        rows = conn.execute("SELECT * FROM audit_logs ORDER BY id DESC LIMIT 150").fetchall()
    return jsonify([dict(r) for r in rows])


@app.route("/api/logs", methods=["DELETE"])
def clear_logs():
    with db_conn() as conn:
        conn.execute("DELETE FROM audit_logs")
        conn.commit()
    broadcast_refresh("logs")
    return jsonify({"ok": True})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    debug = os.environ.get("FLASK_DEBUG", "0").lower() in ("1", "true", "yes")
    app.run(host="0.0.0.0", port=port, debug=debug)
