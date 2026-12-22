# WiseWatch Cloud

One dashboard for every site a customer has. The cameras and the AI stay at the customer's site; only alerts come here.

```mermaid
flowchart LR
  subgraph site["Customer's site"]
    CAM["Cameras"] --> BOX["WiseWatch computer<br/>YOLO + SQLite"]
  end
  BOX -- "alerts, counts, camera health<br/>every 60 s, with the site key" --> API["Cloud API<br/>FastAPI on Render"]
  API <--> DB[("PostgreSQL<br/>on Neon")]
  WEB["Dashboard<br/>on Vercel"] -- "/api/..., with the login cookie" --> API
  PERSON["Customer's browser"] --> WEB
```

| Folder | What it is |
|---|---|
| `../app/cloud_sync.py` | Runs inside WiseWatch at the site and reports to the cloud |
| `api/cloud_api/main.py` | The API: every address the dashboard and the boxes can call |
| `api/cloud_api/migrations/` | The database tables. To change them, add `002_something.sql`; never edit a file that has already run |
| `api/cloud_api/admin.py` | Your own tool: add, suspend and list customers |
| `web/` | The dashboard: plain HTML, CSS and JavaScript, no build step |
| `../render.yaml`, `web/vercel.json` | Settings for Render and Vercel |

**What leaves the site:** camera names, whether each works, alert text, and sightings per hour.
**What never leaves:** video, pictures, camera addresses, the number plates WiseWatch reads, and guards' own watches.
The words of a shared watch are sent, so do not write a person's name in one.

## Try it on your computer

Needs Python 3.12. In `cloud/api`:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m cloud_api.dev
```

Open the link it prints and choose a password. Add a site, paste the two lines it shows into the `.env` of WiseWatch, and
start WiseWatch with `start.bat`. New alerts appear within a minute.
Next time open http://127.0.0.1:8100 . To start again from nothing, stop it and delete `cloud/api/.devdb`.

Tests: `.venv\Scripts\python -m pytest` in `cloud/api`, and `tests/test_cloud_sync.py` in the main project.

## Put it online

Push this repository to GitHub first. Do the steps in this order.

1. **Neon:** make a project in the Singapore region. Copy the connection string (it starts with `postgresql://` and ends with
   `sslmode=require`). It is a password: never put it in a file that goes to GitHub.
2. **Render:** New > Blueprint > choose the repository. It reads `render.yaml` and asks for `DATABASE_URL`: paste the string.
   When it is live, `https://<your-api>.onrender.com/healthz` shows `{"ok":true}`. The tables are made by themselves.
3. **Vercel:** in `web/vercel.json` replace `YOUR-API.onrender.com` with your Render address and push. Then Add New Project >
   the repository > set **Root Directory** to `cloud/web` and the framework to **Other**.
4. **Your first customer**, from your own computer, in `cloud/api`:

   ```powershell
   $env:DATABASE_URL = "the Neon string"
   $env:WEB_URL = "https://your-dashboard.vercel.app"
   .venv\Scripts\python -m cloud_api.admin create-company "Acme Stores" owner@acme.com "Asha Rao"
   ```

   Send the link it prints to the owner. Other commands: `python -m cloud_api.admin --help`.

## Free plans: fine for a demo, not for a customer

- **Neon Free** gives 100 compute-hours a month, about 400 hours of the smallest size. A box that reports every 60 seconds keeps
  the database awake all day, so that runs out after about 16 days and the cloud stops. For a free trial set `sync_seconds: 900`
  in the box's `config.yaml` (alerts then take up to 15 minutes). For a customer, pay.
- **Render Free** sleeps after 15 quiet minutes and takes about a minute to wake.
- **Vercel Hobby:** check its terms before commercial use; plan for Pro.

## How customers are kept apart, and other safety

- A person's company comes from their login, never from the request. Every query is limited to it, and
  `test_one_company_can_never_touch_another` tries to break in through every address.
- Passwords are stored as scrypt hashes. Login cookies, invite links and site keys are stored only as SHA-256 hashes.
- Five password tries a minute per email, 60 sign-ins a minute per address, and 300 requests a minute per person or box. Changing a password signs out every other device.
- Buttons need a header that other websites cannot send, so they cannot act in a signed-in person's name.
- Alerts are deleted 90 days after they arrive (`companies.keep_days`).

## Not built yet

Two-step login, password reset by email (an owner makes a new link instead), phone notifications from the cloud, pictures with
alerts, billing, and Telugu and Hindi on this dashboard.
