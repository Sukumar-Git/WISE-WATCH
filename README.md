# WiseWatch

Search your CCTV in plain words, and catch unusual activity as it happens.

WiseWatch watches camera videos on your own laptop. It finds every person and vehicle,
gives each one a steady ID, reads number plates, and flags running, falls, bags left
behind and loitering. You can type things like "red bike at the main gate" or
"man with a dog", get a WhatsApp ping when something you care about shows up, and read
a short report of each night.

Everything runs on your computer. No account, no cloud, nothing is uploaded anywhere.
(Only if you switch it on: [WiseWatch Cloud](cloud/README.md) shows the alerts of many sites on one page. Video and pictures
still never leave the computer.)

---

## Start it with one command

| You have | Run this in the WiseWatch folder | Then open |
|---|---|---|
| Windows | `.\start.bat` (or double-click it) | http://127.0.0.1:8000 (opens by itself) |
| Mac or Linux | `./start.sh` | http://127.0.0.1:8000 (opens by itself) |
| Docker on Windows | `.\docker-start.bat` (or double-click it) | the page opens by itself |
| Docker on Mac or Linux | `./docker-start.sh` | the address it prints |

With `start.bat` or `start.sh`, sign in with `admin` / `wisewatch` (change it: see [Environment variables](#environment-variables)).

**Docker** needs no Python and no other setup. The Docker start script makes the `.env` file, puts a random admin password in
it if it is empty or still the built-in one (Docker refuses that one), builds the image, starts it and waits until it answers.
Sign in as `admin` with the `WISEWATCH_PASSWORD` you find in `.env`. The first start takes several minutes, later ones seconds.
On Windows it picks the next free port if 8000 is in use. Stop it with `docker-start.bat stop` or `./docker-start.sh stop`.
Your data stays in Docker volumes; `docker compose down -v` deletes it. With your own `.env` ready, plain `docker compose up` works too.
A container cannot see a USB webcam by itself, but `rtsp://` cameras and the browser's own webcam view work.

Other commands: [tests](#tests-one-command) and the [performance check](#performance-check).

---

## Start it on Windows (3 steps)

1. **Install Python once.** Get Python 3.12 from https://www.python.org/downloads/ .
   On the first screen of the installer, tick **"Add python.exe to PATH"**, then click Install.
2. **Unzip** the WiseWatch folder anywhere, for example on your Desktop.
3. **Double-click `start.bat`.**

The first start needs the internet once. It downloads about 1 GB of packages and takes
5 to 15 minutes. After that, every start takes a few seconds and works offline.

Your browser opens WiseWatch by itself at **http://127.0.0.1:8000**.
Keep the black window open while you use WiseWatch. Close it to stop.

**Sign in** with username `admin` and password `wisewatch`.
Change them before you show WiseWatch to anyone: open the `.env` file in Notepad, set
`WISEWATCH_USERNAME=` and `WISEWATCH_PASSWORD=` to your own, save, and start WiseWatch again.
Forgot the password? Just look in the `.env` file, or set a new one there.

**Three roles.** The login above is the **admin**. Give the other people their own login in `.env`
(then start WiseWatch again). A role with no password has no login.

| Role | `.env` settings | What it can do |
|---|---|---|
| **admin** | `WISEWATCH_USERNAME`, `WISEWATCH_PASSWORD` | Everything, including the **Audit log** screen, the access log and the sample data. |
| **supervisor** | `WISEWATCH_SUPERVISOR_USERNAME` (default `supervisor`), `WISEWATCH_SUPERVISOR_PASSWORD` | Every view, including Ask & metrics, the night report and the test message. Sees and manages **everybody's** watches and videos. No audit log, no sample data. |
| **operator** | `WISEWATCH_OPERATOR_USERNAME` (default `operator`), `WISEWATCH_OPERATOR_PASSWORD` | The front-line guard: cameras, Overview, Search, Unusual, Follow, Night Report (read), Timeline, Alerts and reports. Their **own** watches (alerts on their dashboard only) and their **own** videos. No Ask & metrics, no report run, no audit log. |

(`WISEWATCH_VIEWER_USERNAME` / `WISEWATCH_VIEWER_PASSWORD` from older versions still work and mean the operator.)

The server enforces this on **every** request (a plain allow-list in `app/auth.py`), not just by hiding buttons. A role that
asks for something it may not use gets **403**, for example an operator opening `/api/p2/status` or a supervisor opening
`/api/audit`. Every refusal is written to the audit log. A request that is too frequent gets **429** (see
[Safety](#safety-and-privacy-built-in)).

On Mac or Linux, run `./start.sh` in a terminal instead.

---

## Environment variables

Put these in the `.env` file (copy `.env.example`; `start.bat` and `start.sh` do it for you). All are optional.
A real environment variable wins over the same name in `.env`. Docker reads the same file. `.env` is the only place for
secrets: it is in `.gitignore` and `.dockerignore`, so it is never committed or baked into the image.

| Variable | Default | What it does |
|---|---|---|
| `WISEWATCH_USERNAME`, `WISEWATCH_PASSWORD` | `admin`, `wisewatch` | The admin login. Change both. |
| `WISEWATCH_PASSWORD_HASH` | empty | A salted PBKDF2 hash instead of the plain password (make one with `python -m app.hashpw`). Wins over `WISEWATCH_PASSWORD`. |
| `WISEWATCH_SUPERVISOR_USERNAME`, `WISEWATCH_SUPERVISOR_PASSWORD` (or `_PASSWORD_HASH`) | `supervisor`, empty | The supervisor login. No password means no supervisor login. |
| `WISEWATCH_OPERATOR_USERNAME`, `WISEWATCH_OPERATOR_PASSWORD` (or `_PASSWORD_HASH`) | `operator`, empty | The operator login. No password means no operator login. (`WISEWATCH_VIEWER_*` is the old name.) |
| `WISEWATCH_SECRET` | made on the first start | The key that signs the login cookie. If empty, it is kept in `data/session.key`. |
| `WISEWATCH_HOST`, `WISEWATCH_PORT` | from `config.yaml` (`127.0.0.1`, `8000`) | Where the dashboard listens. With Docker, `WISEWATCH_PORT` is the port on your computer. |
| `WISEWATCH_NO_BROWSER` | empty | `1` = do not open a browser on start. Set it in the shell, not in `.env`. |
| `WISEWATCH_NO_CLIP` | empty | `1` = do not download or load CLIP (**Ask** is then off). Set it in the shell, not in `.env`. |
| `WISEWATCH_PBKDF2_ROUNDS` | `600000` | How slow a password hash is. Leave it alone. |
| `WISEWATCH_CONFIG`, `WISEWATCH_ENV` | `config.yaml`, `.env` | Use another settings or secrets file. Set them in the shell. |
| `CALLMEBOT_PHONE`, `CALLMEBOT_APIKEY` | empty | WhatsApp alerts. |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | empty | Telegram alerts (backup). |
| `WISEWATCH_CLOUD_URL`, `WISEWATCH_CLOUD_KEY` | empty | Report alerts to [WiseWatch Cloud](cloud/README.md). Both empty means nothing is sent. |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | Behind a HTTPS proxy: the proxy address to trust (then the cookie is marked `Secure`). |

---

## What you see

- **Light, dark or system:** open the **Aa** button at the top (it is on the login page too) and pick
  **Light**, **Dark** or **System**. System follows your computer and changes by itself when your computer
  switches at sunset. The choice is kept in this browser only.
- **Login page:** the cameras stay locked until you sign in. Tick "Keep me signed in" to stay in
  for 30 days, otherwise you are asked again after 12 hours. Sign out from the round button at
  the top right. Five wrong passwords in a row pause sign-in for a minute.
- **Overview:** today's numbers, the camera wall and the last 24 hours on one screen.
  Press **Ctrl K** (or `/`) anywhere to search footage or jump to a view, and **1 to 7** to switch views.
- **Camera wall:** two sample cameras with live boxes, IDs and motion trails.
- **24-hour timeline:** how busy each hour was, with amber and red marks for unusual moments.
- **Search:** type plain words. Try `red bike at the main gate`, `person with a backpack`,
  `man with a dog`, `car with plate KA01`, `people in the parking after 6pm`.
  If nothing is found, **Look closer** checks the last few seconds of video for that word.
  Search also understands: `red car or blue car`, `cars not in the parking`, `vehicles other than trucks`,
  `person without helmet`, `person with no bag`, `car not red`, `2 hours ago`, `in the last hour`,
  `this morning`, `at 3 o'clock`, `after six pm`, and a lone place word (`gate` finds `main gate`).
  The yellow chips under the box show exactly what it understood.
- **Unusual:** every running, fall, bag left behind and loitering event, with filters.
- **Live Watch:** say what to watch for, like `bag left behind`. WiseWatch pings you when it happens.
- **Night Report:** busiest hours and anything unusual. It runs by itself each night, or press **Run now**.
- **Follow:** pick a person and see where they went next across cameras.
- **Your videos:** drag in your own video file. WiseWatch reads it and makes it searchable.

The dashboard opens with a week of demo history made from the sample videos,
so it looks full from the first second.

**Demo tip:** in **Your videos**, upload `samples/courtyard_3x_speed_running_test.mp4`.
It is the courtyard clip sped up 3 times, so people look like they are running.
Watch the "Running" flags appear in the Unusual tab.

---

## Phase 2 (MC-2): R1 and R2

Two new views in the menu, under **Investigate**:

- **Timeline (R1, key 8):** press **Load 3 samples**. Each video is checked in your browser with
  YOLO11n (ONNX Runtime Web, WebGPU if your browser has it, otherwise WebAssembly). All three sit on
  one timeline with markers. The courtyard videos get the walkway zone. Press **Person in zone > 10 s**:
  it finds people in both courtyard videos in milliseconds. Click a result to jump to it, press
  **Export ±10 s** to download the clip (ffmpeg.wasm). Each index is saved in the browser (IndexedDB)
  and in WiseWatch's database, so opening the page again needs no re-indexing.
- **Ask & metrics (R2, key 9):** type a sentence like `red bike near gate`. Every tracked object's
  picture has a CLIP embedding (CLIP ViT-B/32), and the closest pictures come first.
  You can also ask in Telugu or Hindi, in their own script or typed in English letters
  (`గేటు దగ్గర ఎర్ర సైకిల్`, `gate ke paas laal cycle`). A CCTV word list turns the question into English
  first, and the page shows what it understood. Below it:
  - **Accuracy:** precision and recall of YOLO11n/s/m on 200 hand-labelled frames
    (PASCAL VOC 2007 test, in `data/eval/voc200`). **Measure again** re-runs it.
  - **Speed:** **Measure speed now** times YOLO11n on 40 video frames with WebGPU and with WASM in
    your browser and saves the numbers.
  - **Same person across clips:** pick a person to see the most similar people on other cameras and in
    your uploaded clips. Tip: upload `samples/courtyard_3x_speed_running_test.mp4` in **Your videos** first.

The first start after this update downloads the CLIP model once (about 300 MB, from the Ultralytics
GitHub release) into `models/`. The pill at the top of **Ask & metrics** shows the progress.

Python: use **3.12** (3.11 and 3.13 also work). Python 3.14 is too new for PyTorch on Windows.

---

## Phase 3 (MC-3): R3 Alerts and reports

One more view under **Investigate**: **Alerts & reports** (key **0**). It turns a live picture into evidence.

- **Live source:** your **webcam**, an **RTSP camera**, a video address, or **Run the demo** (a sample video
  played like a live camera). Browsers cannot open `rtsp://` themselves, so run a small gateway
  (go2rtc or MediaMTX) next to the camera and paste its WebRTC (WHEP) address.
- **Rule:** draw a zone on the picture, then choose **enters the zone** or **stays N seconds**, and which
  object (person, car, ...). Every alert beeps, flashes and is listed with its time.
- **Evidence:** each alert keeps frames from 2 s before, at the alert (with the box) and 2 s and 4 s after,
  plus a short WebM clip. Each clip and frame gets a SHA-256 hash (SubtleCrypto).
- **Export report (PDF):** a summary page, then one page per alert with the frames, timestamps, rule,
  clip name and hash. **Evidence JSON** saves the same facts as data.
- **Check a clip:** pick a clip file. It is hashed again and compared with this session's alerts, so a
  changed file is reported as "No match".
- **No video upload:** detection, clips, hashes and the PDF all happen in the page. The **Network check**
  box counts the page's requests and shows "0 bytes of video uploaded".


---

## Safety and privacy built in

- **Passwords are hashed.** WiseWatch keeps only a salted PBKDF2-SHA256 hash of every password in memory, never the plain text.
  To keep the real password out of `.env` as well, run `python -m app.hashpw` and paste its line as `WISEWATCH_PASSWORD_HASH=...`.
  Nothing prints a password: not the start-up message, not the logs, not any API answer.
- **Secrets only in `.env`** (passwords, `WISEWATCH_SECRET`, the WhatsApp and Telegram keys). The session cookie is `HttpOnly`,
  `SameSite=Lax`, and `Secure` behind HTTPS. API answers hide camera addresses and error text from non-admins.
- **Audit log** (admin only: the **Audit log** view, `/api/audit`, `/api/audit.csv`): every sign-in, wrong password, sign-out,
  refusal (403), slow-down (429), and every change or upload, with **who, when, what and from which address**. Request bodies
  are never logged, so passwords and keys cannot end up there. It is kept in `data/access_log.jsonl`.
- **Rate limits (429).** One login can make 60 changes a minute and 120 searches a minute (`protection:` in `config.yaml`); five
  wrong passwords in a row pause sign-in for a minute; one login can hold 10 live pictures open. The answer has a `Retry-After`
  header.
- **Inputs are checked** (lengths, ranges, allowed words, file types and sizes); a bad value is a short `400` or `422` sentence.
  A bug inside the app becomes a plain `500` with a reference number and no internals; the details go to the server log, and the
  app keeps running.
- **All video processing stays in the browser** for the Phase 2 views. The **Network check** box in *Alerts & reports* shows
  "0 bytes of video uploaded"; the browser's Network tab shows the same.

## Languages, alerts and phones

- **English, Telugu and Hindi** on every screen: use the **Aa** button (it is on the login page too). The page is translated
  as you read it, including alerts, toasts, the report screens and the audit log. `python scripts/i18n_audit.py` lists any English
  text that has no translation yet, and the test suite fails if there is one. (The exported PDF report stays in English: the PDF
  fonts have no Telugu or Hindi letters.)
- **Alerts you do not have to read.** A live alert has a red edge, a warning sign, a flashing picture, a three-tone buzzer and,
  where the computer has a voice for the chosen language, a spoken sentence. The buzzer and the voice are **on** by default;
  switch them off in the **Aa** menu. Screen readers hear the alert too.
- **Phones.** The dashboard has no sideways scrolling from 360 px wide. Lighthouse accessibility (360 px wide, signed in):
  **99** for the dashboard and **100** for the login page. Repeat it with
  `npx lighthouse http://127.0.0.1:8000/ --only-categories=accessibility` (add the sign-in cookie with `--extra-headers`).
- **First-run tour.** Five steps explain the main flow. Replay it any time from the round account button, then **Replay the tour**.

## Phase 2 requirements: where each one lives

| Requirement | Where | Checked by |
|---|---|---|
| 3 or more recordings in one timeline with markers | **Timeline** (`static/r1/`) | `tests/js/r1.test.mjs`, `tests/test_browser_flow.py` |
| Filter by class, time range, drawn zone, minimum dwell, under 2 s | **Timeline** search (`static/r1/search.js`) | `tests/js/r1.test.mjs` |
| Click a result to jump to the frame, export the clip around it (10 s each side) | **Timeline** (`exporter.js`, ffmpeg.wasm) | `tests/test_browser_flow.py` |
| Index saved in IndexedDB and reused | `static/r1/store.js` | `tests/js/r1.test.mjs`, `tests/test_phase2.py` |
| Queries like "red bike near gate" (CLIP) | **Ask & metrics** (`app/phase2.py`) | `tests/test_phase2*.py` |
| Precision and recall on 200 labelled frames | **Ask & metrics**, `data/eval/voc200` | `tests/test_phase2.py` |
| Indexing speed, WebGPU against WASM | **Ask & metrics** | `tests/test_phase2.py` |
| Same person across clips | **Ask & metrics** | `tests/test_phase2.py` |
| Live webcam or RTSP rule, alert on zone entry | **Alerts & reports** (`static/r3/`) | `tests/js/r3.test.mjs` |
| Incident report PDF with frames and timestamps | **Alerts & reports** (jsPDF) | `tests/js/r3.test.mjs`, `tests/test_browser_flow.py` |
| SHA-256 of the exported clip | **Alerts & reports** | `tests/js/r3.test.mjs` |
| No video upload | **Network check** box | `tests/test_browser_flow.py` |
| Roles with 403 | `app/auth.py` | `tests/test_auth.py`, `tests/test_roles_v3.py` |
| Validation, 429, errors never crash | `app/guard.py`, `app/main.py` | `tests/test_roles_v3.py`, `tests/test_deploy_theme.py` |
| Hashed passwords, secrets in `.env`, nothing sensitive in answers or logs | `app/auth.py`, `app/hashpw.py` | `tests/test_roles_v3.py` |
| Audit log for admins | **Audit log** view | `tests/test_roles_v3.py` |
| English, Telugu, Hindi | `static/i18n*` | `tests/test_i18n.py` |
| Clear alerts, 360 px, accessibility | `static/access.*`, `static/r3.js` | Lighthouse (above), `tests/test_deploy_theme.py` |
| 5-step replayable tour | `static/onboarding.js` | `tests/test_deploy_theme.py` |
| 10 minutes of video at 1 fps in under 2 minutes | `scripts/perf.py` | [performance check](#performance-check) |
| Tests, 60% or more, one command | `test.bat`, `./test.sh` | the command itself |
| End-to-end flow | `tests/test_browser_flow.py`, `tests/test_e2e.py` | the command itself |
| One-command setup, README | `start.bat`, `./start.sh`, `docker-start.bat`, `./docker-start.sh` | this file |

---

## Tests (one command)

| System | Command |
|---|---|
| Windows | `.\test.bat` |
| Mac or Linux | `./test.sh` |

It installs the test tools, runs everything and prints the coverage. It **fails if less than 60%** of the code in `app/`
is covered (`.coveragerc`). Extra words go to pytest: `test.bat -k roles` runs one group (add `--no-cov`, or the
60% rule fails a partial run).

| What | Where |
|---|---|
| Server: login, three roles, hashed passwords, audit log, 403/422/429, protection, search, alerts, report, phase 2 API, languages | `tests/test_*.py` |
| Browser logic: R1 search, zone and dwell, tracking, YOLO decoding; R3 zone alerts, hashes, PDF | `tests/js/` (Node 22.7 or newer, else skipped) |
| Integration: real video, YOLO, tracker, database, alert, API | `tests/test_e2e.py` |
| **End to end, in a real browser:** sign in, search, index 3 videos, "person in zone > 10 s", live zone alert, PDF, sign out | `tests/test_browser_flow.py` (Chrome, Edge or `playwright install chromium`, else skipped) |

## Performance check

Target: **10 minutes of video, checked at 1 frame a second, indexed in under 2 minutes.** After `test.bat` or `./test.sh`
has installed the tools once:

```
.venv\Scripts\python scripts\perf.py        (Windows)
.venv/bin/python scripts/perf.py            (Mac or Linux)
```

It makes a 10-minute video from the samples and times both ways WiseWatch indexes a recording: the server
(**Your videos**) and the browser (**Timeline**). It exits with an error if either is over the limit.

Measured on a Windows 11 laptop (12 threads, on battery, with another WiseWatch running at the same time):

| Way | Time for 10 minutes of video | Result |
|---|---|---|
| Server (YOLO11n, CPU) | 109.6 s | under 2 minutes |
| Browser (YOLO11n, WebGPU, built-in AMD graphics) | 74.3 s | under 2 minutes |

Loading the models (5 to 19 s, once per start) is not included. The first run also spends a few minutes making the
test video, so run it once before a demo. Details: [docs/test-evidence.md](docs/test-evidence.md).

Add `--backend wasm` to time the browser without a GPU, or `--skip-browser`. To see it in the app, choose
**Check every: 1 s** in **Timeline** and add a recording. The app's own default is finer (0.25 s), which takes longer.

---

## Get WhatsApp alerts (optional, free)

1. Get your free CallMeBot key by following the WhatsApp steps on https://www.callmebot.com .
2. Open the file `.env` in the WiseWatch folder with Notepad, fill in
   `CALLMEBOT_PHONE=` (your number with country code, like +919876543210) and
   `CALLMEBOT_APIKEY=` (your key), save, and restart WiseWatch.

Without a key, alerts still show in the dashboard, so the demo works either way.
Your number and key stay in `.env` only. They are never written into the code.

---

## Change settings

To switch the login off (only on a computer nobody else uses), set `login: false` under `app:`
in `config.yaml`. WiseWatch then refuses to start on an address other computers can reach. `session_hours` and `remember_days` there set how long a sign-in lasts.

Open `config.yaml` with Notepad. Each line has a short note. The most useful ones:

| Setting | What it does |
|---|---|
| `model: weights: auto` | Picks the most accurate YOLO26 model this computer runs live on all its cameras: it is timed at each start. `small`, `medium` or `large` always uses that one. |
| `model: device: auto` | Uses an NVIDIA graphics card if there is one. Run `gpu-setup.bat` once to switch it on (Windows, about 3 GB). |
| `processing: fps: auto` | Frames checked per second on live cameras: 8 with a graphics card and up to 3 cameras, else 4. 8 catches running better. |
| `cameras:` | Point `source` at your own video file, a webcam (`0`) or an `rtsp://` camera link. |
| `demo: enabled: true` | Set to `false` for real use, so the demo history is not shown. |
| `storage: keep_days: 30` | Live sightings and pictures older than this are deleted each night. `0` keeps everything. |
| `app: host` | Use `0.0.0.0` to open the dashboard from a phone on the same Wi-Fi. |

Restart WiseWatch after a change.

### Which AI model, and why

Measured on an RTX 3050 laptop card (December 2026), confidence 0.35. F1 combines "found it" and "was right"; 1.0 is perfect.

| Model | 200 photos labelled by people, 640 wide | 40 frames of the sample cameras | Time a frame |
|---|---|---|---|
| YOLO11s, 640 wide (before) | 0.865 | 0.934 | 16 ms |
| **YOLO26m, 960 wide (now, with a card)** | **0.875** | **0.991** | **29 ms** |
| YOLO26x, 960 wide (the biggest) | 0.867 | 0.997 | 71 ms |

The camera frames were labelled by two bigger models that agreed (YOLO11x and YOLO26x), not by people, so that column flatters
YOLO26x and is a guide only. A newer model is not always better: put its `.pt` file in `models/`, set `weights: models/<file>.pt`,
and compare it on your own cameras before you keep it.

### Running 4 live cameras

All cameras share one detection model, so the computer's speed is split between them.

1. In `config.yaml`, add each camera under `cameras:` (a ready-made example is in the file).
   Use the `rtsp://` link from the camera. WiseWatch reads RTSP over TCP, which avoids smeared frames.
2. Keep `processing: fps: auto` (or set `2` on a slow laptop) and `model: weights: auto`.
   `auto` now works out how many cameras there are and picks a model that is quick enough for all of them.
3. Set `demo: enabled: false` so the sample history does not fill the database.
4. If the computer is still struggling, set `features: wider_object_list: false`, or `number_plates: false`.
   Those two extras use the most background CPU.

If a computer cannot keep up, WiseWatch checks fewer pictures per second instead of showing an old picture:
the dashboard stays live. A camera that sends nothing for 20 seconds is reconnected by itself.
Sightings and pictures older than `storage: keep_days` (30 by default) are cleaned up every night, so the disk does not fill up.

---

## Deploy it (server or Docker)

WiseWatch runs the same way on a laptop and on a server. Before other people can reach it:

1. **Set your own password.** Copy `.env.example` to `.env` and set `WISEWATCH_PASSWORD` (and
   `WISEWATCH_USERNAME`). WiseWatch refuses to start on a non-local address (`WISEWATCH_HOST=0.0.0.0`) while the
   built-in password is still in use.
2. **Turn the demo off:** `demo: enabled: false` in `config.yaml`, and point `cameras:` at your real cameras.
3. **Put HTTPS in front** (Caddy, nginx or a cloud load balancer) and set `FORWARDED_ALLOW_IPS=` to the proxy's
   address. Behind HTTPS the sign-in cookie is marked `Secure`. Live pictures are a stream, so turn proxy
   buffering off for `/api/cameras/` and for `/ws` (websocket upgrade). Pass the `Host` header on, or set
   `public_url` in `config.yaml` to your https address: requests that seem to come from another website are refused.
4. **Start it:**

```
docker compose up --build -d
```

The container needs no browser, keeps the database, pictures and uploads in the `data` volume and the CLIP model
in the `models` volume, and answers `GET /healthz` (no login, no private data) for Docker, load balancers and
uptime checks. Without Docker: `WISEWATCH_HOST=0.0.0.0 python -m app` after `pip install -r requirements.txt`.

Environment settings (they win over `config.yaml`): `WISEWATCH_HOST`, `WISEWATCH_PORT`, `WISEWATCH_NO_BROWSER=1`,
`WISEWATCH_NO_CLIP=1` (skip the picture-embedding search on a very small server), `FORWARDED_ALLOW_IPS`.

Back up the `data` volume (`wisewatch.db`, `snapshots/`, `session.key`). The database is cleaned every night
(`storage: keep_days`), so it stays small on a real deployment.

Speed notes for a server: pages and API answers are compressed, the dashboard numbers are kept for 5 seconds,
the search table of the picture-embedding search grows as new objects are seen instead of being rebuilt,
and the busy queries have indexes. A few seconds after the very first start the CLIP search table is built once
(about 6 seconds for 75,000 objects); after that, questions take well under a second.

---

## How it works

```mermaid
flowchart LR
  subgraph browser["Browser (dashboard)"]
    UI["Overview, Search, Live Watch, Report"]
    R1["Timeline (R1)<br/>YOLO11n, ONNX Runtime Web"]
    R3["Alerts and reports (R3)<br/>zone rules, SHA-256, jsPDF"]
    IDB[("IndexedDB<br/>saved indexes")]
  end
  CAM["Webcam or RTSP<br/>through a WebRTC gateway"] --> R3
  FILE["Recordings on this computer"] --> R1
  R1 <--> IDB
  subgraph server["WiseWatch server (Python, FastAPI)"]
    GATE["Login gate<br/>roles, watermark, access log"]
    API["API and live WebSocket"]
    PIPE["Camera workers<br/>YOLO26, ByteTrack, plates, tags"]
    ASK["Ask in words (R2)<br/>CLIP, re-identification"]
    DB[("SQLite and<br/>snapshot pictures")]
  end
  UI <--> GATE
  R1 -- "index only, no video" --> GATE
  GATE <--> API
  API <--> DB
  API <--> ASK
  ASK <--> DB
  SRC["Cameras and uploaded videos"] --> PIPE --> DB
  PIPE -- "new sightings" --> WATCH["Live Watch"] --> PHONE["WhatsApp or Telegram"]
```

1. **YOLO26** (bundled in `models/`; the browser views use YOLO11n) finds people, vehicles, bags and animals in each frame.
2. **ByteTrack** links the boxes into one steady ID per object and keeps its path.
3. A small plate finder and reader read number plates on vehicles.
4. A wider list of 4,585 everyday words (helmet, ladder, dog, jacket ...) tags each sighting.
5. Simple rules on how a box moves flag running, falls, bags left behind and loitering.
6. Every sighting goes into a local SQLite database with a snapshot picture.
7. Search turns your words into filters (thing, colour, place, time, plate). No chatbot is used.

The detection models are already in the `models` folder. Only CLIP (for **Ask**) is downloaded, once, on the first start.

---

## Protecting streams and recordings

Every live picture is **stamped with the name of the person watching and the time**, tiled over the
whole picture. Each person gets their own stamped copy (the camera's own picture is not changed), so if
a screen recording or phone photo leaks, it shows whose login it came from. This applies to the camera
wall, the big camera view and the viewer page.

- **Who watched what:** every time a login opens a live camera or a saved recording, WiseWatch notes
  the name, the camera, the time and the address. Admins can read the list at `/api/protection`
  (it also shows how many live pictures each login has open). The file is `data/access_log.jsonl`.
- **Limit per login:** one login can hold `max_streams_per_user` live pictures open at once (10 by default).
  More than that is refused with "429", so one stolen login cannot pull every camera many times over.
- **Recordings:** sent so that browsers and proxies keep no copy, and the video player's download button
  is hidden. Viewers cannot open recordings at all.
- **Settings:** the `protection:` block in `config.yaml` switches each part on or off.

Honest limit: nothing can stop someone from filming their own screen. The stamp is there so that a
leak can be traced, not prevented. The hidden download button is a courtesy, not a lock.

---

## Honest limits

- **Number plates** are read when the plate is at least about 11 pixels tall in the picture.
  Far-away or blurry CCTV plates often cannot be read. The sample videos have no readable plates.
- **Running** needs about 8 frames a second. Uploaded videos use 8. Live cameras use 4 by default.
- **Falls and bags left behind** were tested with made-up box movements, not real footage,
  because the sample videos have none. Treat them as early versions.
- **"Man with a dog" style searches** use the wider word list, which is less sure than the main
  detector. Check the picture before you rely on it.
- **Tested on Windows 11** (tests, performance, browser) and in Docker (Linux). Not tested on a Mac.

---

## If something goes wrong

- **"Python is not installed yet"**: install Python as in step 1, and tick "Add python.exe to PATH".
- **Setup stopped half way**: check the internet, delete the `.venv` folder, and double-click `start.bat` again.
- **Browser did not open**: open http://127.0.0.1:8000 yourself.
- **"Port 8000 is in use"**: WiseWatch may already be open in another window. Otherwise change `port: 8000` in `config.yaml` to `8001`, and open http://127.0.0.1:8001 .
- **Very slow**: set `weights: small` in `config.yaml`, or close other heavy programs.

---

## Folder map

| Folder | What is in it |
|---|---|
| `app/` | The Python code (server, login, camera reader, search, alerts, report) |
| `static/` | The login page and the dashboard (HTML, CSS, JavaScript) |
| `models/` | The bundled model files |
| `samples/` | Sample videos |
| `data/` | The database and snapshot pictures (made on first start) |
| `tests/` | Automatic tests. Run `test.bat` or `./test.sh` |
| `scripts/` | `perf.py` (performance check) and `make_eval_set.py` |
| `docs/` | Test and performance evidence |
| `Dockerfile`, `docker-compose.yml` | The one-command Docker setup |

Credits: YOLO11 and YOLOE models by Ultralytics (AGPL-3.0). Plate models from
open-image-models and fast-plate-ocr (MIT). Sample clips: OpenCV and Intel IoT DevKit sample videos.
