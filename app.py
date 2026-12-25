import os
import sqlite3
import time
from datetime import datetime, timezone
from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS
from werkzeug.security import check_password_hash, generate_password_hash

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("DATABASE_PATH", os.path.join(BASE_DIR, "aether.db"))

app = Flask(__name__, static_folder=BASE_DIR)
CORS(app)


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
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
    # Seed default Admin (Aa / 11) and Demo Member (user@aether.app / demo123)
    if not cur.execute("SELECT 1 FROM users WHERE email = ?", ("Aa",)).fetchone():
        cur.execute(
            "INSERT INTO users (id, name, email, password_hash, role, status, last_app, last_seen, pw_updated, visits) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("u_admin", "Super Admin", "Aa", generate_password_hash("11"), "Admin", "Offline", "Admin Dashboard", now_iso(), "Default", 0),
        )
    if not cur.execute("SELECT 1 FROM users WHERE email = ?", ("user@aether.app",)).fetchone():
        cur.execute(
            "INSERT INTO users (id, name, email, password_hash, role, status, last_app, last_seen, pw_updated, visits) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("u_demo", "Demo Member", "user@aether.app", generate_password_hash("demo123"), "Member", "Offline", "Aether Login", now_iso(), "Default", 0),
        )
    conn.commit()
    conn.close()


def add_log(severity, action, target, detail, actor="Super Admin"):
    conn = get_db()
    conn.execute(
        "INSERT INTO audit_logs (severity, action, target, detail, actor, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (severity, action, target, detail, actor, now_iso()),
    )
    conn.commit()
    conn.close()


init_db()


SITES_DIR = os.path.join(BASE_DIR, "sites")
os.makedirs(SITES_DIR, exist_ok=True)


def list_mounted_sites():
    mounted = [
        {"name": "Aether Login Portal", "path": "/"},
        {"name": "PokoPlay", "path": "/pokoplay"},
        {"name": "Doodle Strike 3D", "path": "/doodle"},
        {"name": "PulseAdmin Control Center", "path": "/admin"},
    ]
    if os.path.isdir(SITES_DIR):
        for entry in sorted(os.listdir(SITES_DIR)):
            full = os.path.join(SITES_DIR, entry)
            if entry.startswith(".") or entry.lower() == "readme.txt":
                continue
            if os.path.isfile(full) and entry.lower().endswith(".html"):
                mounted.append({"name": os.path.splitext(entry)[0], "path": f"/sites/{entry}"})
            elif os.path.isdir(full) and os.path.isfile(os.path.join(full, "index.html")):
                mounted.append({"name": entry, "path": f"/sites/{entry}/"})
    return mounted


@app.route("/")
@app.route("/login")
@app.route("/hub")
@app.route("/pokoplay")
@app.route("/doodle")
@app.route("/admin")
def serve_index():
    return send_from_directory(BASE_DIR, "index.html")


@app.route("/sites")
@app.route("/api/sites")
def api_sites():
    return jsonify({"sites": list_mounted_sites()})


@app.route("/sites/<path:filename>")
def serve_extra_site(filename):
    target = os.path.join(SITES_DIR, filename)
    if os.path.isdir(target):
        index_file = os.path.join(filename, "index.html")
        return send_from_directory(SITES_DIR, index_file)
    return send_from_directory(SITES_DIR, filename)


@app.route("/health")
@app.route("/api/status")
def health():
    return jsonify({
        "status": "ok",
        "server": "aether-pulseadmin",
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

    conn = get_db()
    try:
        uid = f"u_{int(time.time() * 1000)}"
        conn.execute(
            "INSERT INTO users (id, name, email, password_hash, role, status, last_app, last_seen, pw_updated, visits) VALUES (?, ?, ?, ?, 'Member', 'Online', 'User Hub', ?, 'Just now', 1)",
            (uid, name, email, generate_password_hash(password), now_iso()),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        return jsonify({"error": "An account with that email already exists."}), 409
    conn.close()
    add_log("info", "USER_REGISTERED", name, f"Registered via API ({email})", "Portal")
    return jsonify({"id": uid, "name": name, "email": email, "role": "Member"}), 201


@app.route("/api/auth/login", methods=["POST"])
def login():
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or data.get("username") or "").strip()
    password = data.get("password") or ""

    conn = get_db()
    row = conn.execute("SELECT * FROM users WHERE lower(email) = lower(?)", (email,)).fetchone()
    if not row or not check_password_hash(row["password_hash"], password):
        conn.close()
        add_log("warning", "FAILED_LOGIN", email or "unknown", "Invalid credentials", "Portal")
        return jsonify({"error": "Invalid credentials."}), 401
    if row["status"] == "Suspended":
        conn.close()
        return jsonify({"error": "Account is suspended."}), 403

    conn.execute(
        "UPDATE users SET status = 'Online', last_seen = ?, visits = visits + 1 WHERE id = ?",
        (now_iso(), row["id"]),
    )
    conn.commit()
    conn.close()
    add_log("info", "USER_LOGIN", row["name"], f"Signed in ({row['role']})", row["name"])
    return jsonify({"id": row["id"], "name": row["name"], "email": row["email"], "role": row["role"]})


# ---- USERS ----
@app.route("/api/users", methods=["GET"])
def list_users():
    conn = get_db()
    rows = conn.execute(
        "SELECT id, name, email, role, status, last_app AS app, last_seen AS lastSeen, pw_updated AS pwUpdated, visits FROM users ORDER BY last_seen DESC"
    ).fetchall()
    conn.close()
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
    conn = get_db()
    try:
        conn.execute(
            "INSERT INTO users (id, name, email, password_hash, role, status, last_app, last_seen, pw_updated, visits) VALUES (?, ?, ?, ?, ?, 'Offline', 'Aether Login', ?, 'Just now', 0)",
            (uid, name, email, generate_password_hash(password), role, now_iso()),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        return jsonify({"error": "Email already exists."}), 409
    conn.close()
    add_log("info", "USER_CREATED", name, f"Created {role} account ({email})")
    return jsonify({"id": uid, "name": name, "email": email, "role": role}), 201


@app.route("/api/users/<uid>", methods=["PUT", "PATCH"])
def update_user(uid):
    data = request.get_json(silent=True) or {}
    conn = get_db()
    row = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
    if not row:
        conn.close()
        return jsonify({"error": "User not found."}), 404
    name = data.get("name", row["name"])
    email = data.get("email", row["email"])
    role = data.get("role", row["role"])
    status = data.get("status", row["status"])
    conn.execute("UPDATE users SET name=?, email=?, role=?, status=? WHERE id=?", (name, email, role, status, uid))
    conn.commit()
    conn.close()
    add_log("info", "USER_UPDATED", name, f"Updated role={role}, status={status}")
    return jsonify({"id": uid, "name": name, "email": email, "role": role, "status": status})


@app.route("/api/users/<uid>/password", methods=["POST"])
def change_password(uid):
    data = request.get_json(silent=True) or {}
    new_pw = data.get("password") or ""
    if len(new_pw) < 4:
        return jsonify({"error": "Password must be at least 4 characters."}), 400
    conn = get_db()
    row = conn.execute("SELECT name FROM users WHERE id = ?", (uid,)).fetchone()
    if not row:
        conn.close()
        return jsonify({"error": "User not found."}), 404
    conn.execute("UPDATE users SET password_hash=?, pw_updated='Just now' WHERE id=?", (generate_password_hash(new_pw), uid))
    conn.commit()
    conn.close()
    add_log("info", "PASSWORD_CHANGED", row["name"], "Password updated by admin")
    return jsonify({"ok": True, "id": uid})


@app.route("/api/users/<uid>", methods=["DELETE"])
def delete_user(uid):
    conn = get_db()
    row = conn.execute("SELECT name FROM users WHERE id = ?", (uid,)).fetchone()
    if not row:
        conn.close()
        return jsonify({"error": "User not found."}), 404
    conn.execute("DELETE FROM users WHERE id = ?", (uid,))
    conn.commit()
    conn.close()
    add_log("critical", "USER_REMOVED", row["name"], f"Deleted user {uid}")
    return jsonify({"ok": True, "deleted": uid})


# ---- LIVE VISITORS / PRESENCE ----
@app.route("/api/visitors", methods=["GET"])
def list_visitors():
    cutoff = int(time.time()) - 20
    conn = get_db()
    conn.execute(
        "UPDATE visitors SET status = 'left', left_at = ? WHERE status = 'online' AND last_beat < ?",
        (now_iso(), cutoff),
    )
    conn.commit()
    rows = conn.execute(
        "SELECT id, name, email, app, page, ip, location, device, status, arrived_at AS arrivedAt, left_at AS leftAt FROM visitors ORDER BY last_beat DESC LIMIT 100"
    ).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@app.route("/api/visitors", methods=["POST"])
def record_visitor():
    data = request.get_json(silent=True) or {}
    vid = str(data.get("id") or f"v_{int(time.time() * 1000)}")
    event = (data.get("event") or "join").lower()
    is_leave = event == "leave" or (data.get("status") or "").lower() == "left"
    ip = request.headers.get("X-Forwarded-For", request.remote_addr or "Unknown").split(",")[0].strip()
    ts_int = int(time.time())
    iso = now_iso()

    conn = get_db()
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
    conn.close()
    return jsonify({"ok": True, "id": vid, "status": "left" if is_leave else "online"})


@app.route("/api/logs", methods=["GET"])
def list_logs():
    conn = get_db()
    rows = conn.execute("SELECT * FROM audit_logs ORDER BY id DESC LIMIT 100").fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=True)
