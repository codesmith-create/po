# Aether Portal + PulseAdmin (All-in-One Server Connected)

Complete Python (Flask + SQLite) server and frontend (`index.html`) pre-connected to **`https://messegex.onrender.com`**, with full user activity monitoring, Admin User Inspector (`Inspect` button), server-connected games (`PokoPlay` and `Doodle Strike 3D`), and MP3 media/sound cues.

## Local Quick Start
```bash
pip install -r requirements.txt
python app.py
```
Open `http://127.0.0.1:5000` in your browser.

## Deploy to Render (`https://messegex.onrender.com`)
The root `render.yaml` defines the `messegex` web service, its health check, and the commands needed to run it. In Render, create a new Blueprint Instance from this repository and deploy the `messegex` service. Once the deploy is live, check `https://messegex.onrender.com/health`.

## Media / Sound Cue Files (Optional)
Place any of these files in the **same root folder** as `index.html` and `app.py` (no subfolder needed):
- `ld.mp3` — Plays on the loading / intro splash screen
- `be.mp3` + `be.mp4`/`be.png`/`be.jpg` — Plays/shows when submitting blank username or password
- `pw.mp3` — Plays when the username is right but the password is wrong
- `upr.mp4`, `upr.png`, or `upr.jpg` (fallback `upr.mp3`) — Shows after right username & password before entering the dashboard
- `upw.mp4`, `upw.png`, or `upw.jpg` (fallback `upw.mp3`) — Shows on wrong username/login error
- `admin.mp3` — Plays when entering the admin login page
- `let.mp3` — Plays when pressing Logout

*(If a file isn't added yet, the portal skips it automatically without freezing.)*

## Default Accounts
- **Standard User:** `user@aether.app` / `demo123`
- **Admin:** Username `Aa` / Password `11` (click logo 5 times, press `Ctrl + Shift + A`, or tap the bottom-right dot)

## API Endpoints
- `GET /` — Serves `index.html`
- `GET /<media>.mp3` — Serves `upw.mp3`, `upr.mp3`, `admin.mp3`, `let.mp3` from the root directory
- `GET /health` — Server status check
- `POST /api/auth/login` — Authenticate user or admin
- `POST /api/auth/register` — Register new user
- `POST /api/auth/logout` — Mark user offline and log logout event
- `GET /api/users` | `POST /api/users` | `PUT /api/users/<id>` | `DELETE /api/users/<id>`
- `POST /api/users/<id>/password` — Change user password
- `GET /api/users/<id>/activity` — Full User Inspector data (profile, sessions, activity timeline, game scores)
- `GET /api/visitors` | `POST /api/visitors` — Live visitor presence tracking
- `GET /api/activity` | `POST /api/activity` — Live user & game activity monitoring
- `GET /api/games/scores` | `POST /api/games/scores` — PokoPlay & Doodle Strike 3D server scores
- `GET /api/logs` — Admin audit logs
