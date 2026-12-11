# FIS (Farming Irrigation System)

Version: **0.5.10**

FIS is a Flask irrigation-planning application for organizing farm projects, field geometry, irrigation networks, trees, and engineering validation.

## Features

- Workflow navigation organized into eight tabs: Project, Water Resource, Geometry, Pipes, Trees, Components, Estimation, and Report.
- Water Resource section with Well, Basin, and Other sub-tabs, built with the Sectors layout: each tab lists the project's sources of its kind with add, edit, rename, remove and validate actions over a page map.
- Manage projects, boundaries, sectors, zones, rows, and trees.
- Import KML/KMZ geometry, including field boundaries, overlay features and water sources; a basin or reservoir drawn as a KML polygon is listed as a source at its centroid.
- AI-generate sectors (with an optional elevation-aware contour-band strategy) and zones.
- AI-generate the full piping network (main, zone and lateral pipes plus driptubes) with hydraulic sizing, pressure/elevation design and a KPI report.
- Maintain multiple water sources (well, basin, reservoir, pump, canal) per project.
- Draw polygons, lines, and markers with the Geometry map editor.
- Select and multi-select sectors/zones from the map and sync them with table actions.
- Generate and edit tree rows per zone from the dedicated Rows workflow tab.
- Confirm destructive or major actions with a shared Bootstrap modal instead of browser dialogs.
- Project map showing only the sector layout, the water sources (one marker per well, basin, reservoir, pump or canal) and an elevation heatmap with its own toggle and gradient legend.
- View project geometry and irrigation elements on a Leaflet map.
- Configure main and sub-pipes, valves, driplines, and network components.
- Auto-compute a whole-project cost estimate with editable unit prices, then review the 5-year return on investment (ROI %, payback, yearly cash flow) with assumptions saved per project.
- Attach land/owner/other documents to a project.
- Run engineering validation and review elevation-aware reports.
- Generate the DPA technical report (Rapport Technique) from the Report → DPA sub-tab: the sub-tab lists the printed chapters with the entry each one needs, and its circle button opens the printable report (company header and legal footer on every sheet, client documents, water needs, irrigation posts, pipes, pressures, pumps, basin, monthly water balance, quote, plans, test bulletin and catalogue) — filled from the project entries, with the report's own header/footer and document scans saved under `project.spec.dpa`.
- Forgotten-password flow on the login page: a single-use temporary password is e-mailed and sent over WhatsApp, a new password is forced at first sign-in, and an unused temporary password that is requested again disables the account until an administrator re-enables it.
- Send a direct WhatsApp message to a project's Project Admin or Owner from the project page.
- Use the bilingual English/Arabic interface.

## Requirements

- Python 3.10 or newer
- MongoDB

## Run locally

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:MONGO_URI = 'mongodb://localhost:27017/FIS'
$env:SECRET_KEY = 'set-a-unique-random-secret-before-use'
python app.py
```

The application is served at `http://127.0.0.1:5000`. If `SECRET_KEY` is unset, a random key is generated for local development and sessions reset when the process restarts. Set a unique, persistent `SECRET_KEY` and configure MongoDB appropriately before deployment.

### E-mail (temporary passwords)

The Forget Password tab sends a one-time password over SMTP. Use any mail account; set these before starting the app:

```powershell
$env:SMTP_HOST = 'smtp.gmail.com'
$env:SMTP_PORT = '587'
$env:SMTP_USER = 'you@example.com'
$env:SMTP_PASSWORD = 'app-password'
$env:SMTP_FROM = 'you@example.com'   # defaults to SMTP_USER
$env:SMTP_USE_TLS = '0'              # only for a relay without STARTTLS
```

Without SMTP settings the message, temporary password included, is written to `logs/irrigation.log`, which is enough to exercise the flow locally.

### WhatsApp (Blueticks)

The same one-time password also goes to the phone number saved on the account, and the project page has a WhatsApp composer that messages the Project Admin or the Owner. Messages are sent through the Blueticks REST API (https://blueticks.co) from the WhatsApp number linked to that account.

Create a key at https://dev.blueticks.co, then either set it in the environment:

```powershell
$env:BLUETICKS_API_KEY = 'bt_live_...'
$env:WHATSAPP_DEFAULT_COUNTRY_CODE = '216'   # prefix for local numbers
$env:WHATSAPP_TIMEOUT = '15'                 # seconds
```

or keep it in a `.env` file at the project root, which the application loads on startup and git ignores:

```
BLUETICKS_API_KEY=bt_live_...
WHATSAPP_DEFAULT_COUNTRY_CODE=216
```

Phone numbers can be written with a country prefix (`+216 ...`, `00216 ...`) or locally (`12345678`); the local form gets `WHATSAPP_DEFAULT_COUNTRY_CODE`. The Project Admin's number comes from that user's profile, the Owner's from the project settings. Without `BLUETICKS_API_KEY` the message is written to `logs/irrigation.log` instead of being sent, so the flow still works locally.

## Docker deployment

The application also ships as a container image that runs as two processes - the web app under gunicorn and an event consumer - next to MongoDB and RabbitMQ:

```powershell
copy .env.example .env      # set SECRET_KEY (required with more than one worker)
docker compose up -d --build
```

The app is then on <https://localhost> (nginx, self-signed certificate on first start) and the RabbitMQ management UI on <http://localhost:15672>. The gunicorn port stays published on loopback only (`http://localhost:8000`) for debugging. Operational probes: `/healthz` (liveness) and `/readyz` (MongoDB, plus the broker state); both also answer over https. Every write path publishes a domain event to the `fis.events` topic exchange; the `worker` service consumes them into the append-only `event_log` collection, readable by an admin at `/ops/events`.

### HTTPS

`nginx` is the only service exposed to the network. It terminates TLS on 443 (TLS 1.2/1.3, HSTS, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`), answers `/.well-known/acme-challenge/`, redirects every other request from port 80 to https, and proxies to the app with `X-Forwarded-Proto/Host/For`. The app trusts exactly one proxy hop (`TRUSTED_PROXY_HOPS=1`, Werkzeug `ProxyFix`), so `url_for()` and redirects stay https, and the session cookie is HTTPS-only (`SESSION_COOKIE_SECURE=1`).

With no certificate in `docker/nginx/certs/` the container generates a self-signed one for `SERVER_NAME` (default `localhost`, valid `SELF_SIGNED_DAYS`, 365) so the stack works immediately - browsers warn until a trusted certificate is installed. Two ways to install one:

- **Let's Encrypt.** Point `SERVER_NAME` at the public host name, open ports 80 and 443 to it, then:

  ```powershell
  $env:SERVER_NAME="irrigation.example.com"; $env:ACME_EMAIL="you@example.com"
  docker compose --profile certs run --rm certbot
  ```

  The certificate lands in `docker/nginx/certs/live/<SERVER_NAME>/`; set `TLS_CERT=/etc/nginx/certs/live/<SERVER_NAME>/fullchain.pem` and `TLS_KEY=/etc/nginx/certs/live/<SERVER_NAME>/privkey.pem` in `.env`, `docker compose up -d nginx`, and repeat the `certbot` command (plus `docker compose exec nginx nginx -s reload`) to renew. Use `ACME_STAGING=1` while testing: the staging CA has generous rate limits but untrusted certificates.
- **Your own certificate.** Drop `fullchain.pem` and `privkey.pem` into `docker/nginx/certs/` (the default paths) and `docker compose restart nginx`.

Set `HTTP_PORT`/`HTTPS_PORT` when 80/443 are already taken on the host; `SESSION_COOKIE_SECURE=0` is only needed to sign in over plain `http://localhost:8000` while debugging.

### CSRF and rate limiting

Every state-changing route (POST, PUT, PATCH, DELETE) requires a CSRF token (Flask-WTF `CSRFProtect`), so a form posted from another site is refused with `400`. Each page renders the token in `<meta name="csrf-token">`; a small script in `base.html` copies it into every form as a hidden `csrf_token` field and sends it as `X-CSRFToken` on `fetch`/`XMLHttpRequest` calls, which covers the forms and map actions the page builds in JavaScript. Set `WTF_CSRF_ENABLED=0` only for a script that authenticates through the API.

`/login` accepts 30 attempts per minute and `/forgot-password` 10 per minute, per client IP (Flask-Limiter). The counters live in MongoDB, so the limit holds across the four gunicorn workers; a database hiccup does not lock users out. A refused attempt is redirected to the login page with a "Too many attempts" message instead of a bare `429`.

### Audit trail

Every security event writes one JSON line to the application log (`/app/logs/irrigation.log`, in the `app-logs` volume, and on the container output):

```
2026-11-29 09:12:04,713 INFO [irrigation] auth.event {"ts": "2026-11-29T09:12:04+00:00", "event": "login", "outcome": "success", "user_id": 3, "account": "koul", "role": "Admin", "username": "koul", "ip": "203.0.113.24", "forwarded_for": "203.0.113.24", "method": "POST", "path": "/login", "ua": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) ...", "auth_method": "password"}
2026-11-29 09:12:41,220 WARNING [irrigation] auth.event {"ts": "2026-11-29T09:12:41+00:00", "event": "login", "outcome": "failure", "reason": "bad_password", "user_id": 5, "account": "ssed", "role": "Project Admin", "username": "ssed", "ip": "198.51.100.7", "forwarded_for": "198.51.100.7", "method": "POST", "path": "/login", "ua": "curl/8.5.0"}
```

The events are `login` (success/failure with `reason`: `unknown_user`, `bad_password`, `account_disabled`, and `method`: `password` or `temporary_password`), `logout`, `password_reset` (with `channels`: `email`, `whatsapp` or `log`), `password_set`, `access_denied` (role rule, with the `endpoint` and `project_id`), `csrf_rejected` and `rate_limited`. Each line carries the client `ip` (the real address, unwrapped from nginx's `X-Forwarded-For`), the raw `forwarded_for` header, the user agent and the method and path.

A signed-in page view writes an `access.event` line with the same identity and address fields, so the log answers "who opened what, from where"; set `AUDIT_REQUESTS=0` to keep only the security events. Passwords, temporary passwords, password hashes, session cookies and CSRF tokens are never written - the log records *which* account was attempted, not the secret that was sent.

Read it live with `docker compose logs -f web | grep -E 'auth\.event|access\.event'`, from the file with `docker compose exec web grep auth.event /app/logs/irrigation.log`, or ship the volume to a log collector. The file rotates at 10 MB with five backups; the container output is additionally captured by Docker, so `docker compose logs` keeps a second copy until the containers are recreated.

MongoDB runs in its own `mongo` container and keeps its data in the `mongo-data` volume; `web` and `worker` wait for it to be healthy before starting. Set `MONGO_URI` in `.env` to use an external cluster (e.g. `mongodb+srv://...`) instead - both processes then use that and the container stays idle. The container is also published on loopback port 27018, so MongoDB Compass can open `mongodb://127.0.0.1:27018/FIS`; `MONGO_PORT`, `WEB_PORT`, `RABBITMQ_PORT` and `RABBITMQ_MANAGEMENT_PORT` move the published ports when the defaults are taken.

See [MICROSERVICES.md](MICROSERVICES.md) for the service map, the event catalogue, the extraction phases and the performance review behind this setup. Running without Docker is unchanged (`python app.py`); without a broker the app simply publishes nothing.

## Database

The app uses the **`FIS`** database with two data collections, `user` and `project`, plus the derived `ui_registry` collection that mirrors the UI pages and modal forms. Project geometry, pipes, components and reports are embedded in the project document. The schema, validators and indexes are created automatically at startup; the first registered account becomes the `Admin`. See [DATABASE.md](DATABASE.md) for the full model and role rules.

## Release notes

See [CHANGELOG.md](CHANGELOG.md).