# Aether Portal + PulseAdmin (Python Flask Backend)

Complete Python (Flask + SQLite) server serving `index.html` (Aether Crystal Liquid Login, PokoPlay, Doodle Strike 3D, and PulseAdmin Control Center) with real REST API endpoints for users, passwords, logins, and live visitor tracking.

## Local Quick Start
```bash
pip install -r requirements.txt
python app.py
```
Open `http://127.0.0.1:5000` in your browser.

## Deploy to Render (`https://messegex.onrender.com`)
- **Build Command:** `pip install -r requirements.txt`
- **Start Command:** `gunicorn app:app`

## Default Demo Accounts
- **Standard User:** `user@aether.app` / `demo123`
- **Secret Admin:** Username `Aa` / Password `11` (click the logo 5 times, press `Ctrl + Shift + A`, or tap the bottom-right dot)

## API Endpoints
- `GET /` — Serves `index.html`
- `GET /health` — Server status check
- `POST /api/auth/login` — Authenticate user or admin
- `POST /api/auth/register` — Register new user
- `GET /api/users` | `POST /api/users` | `PUT /api/users/<id>` | `DELETE /api/users/<id>`
- `POST /api/users/<id>/password` — Change user password
- `GET /api/visitors` | `POST /api/visitors` — Live visitor presence tracking
- `GET /api/logs` — Admin audit logs
