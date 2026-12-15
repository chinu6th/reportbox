# Deploying ReportBox (one customer per deployment)

Each customer gets their own deployment: a **studio** container (authoring, DEV/UAT) and a **reports**
container (PROD, no LLM), with that customer's configuration, knowledge, catalog and state. Customers never
share a server, so their data stays apart.

## 1. Run it with Docker Compose

Prerequisites: Docker with Compose v2, and a database the containers can reach (read-only login).

```bash
cp .env.template .env                                    # LLM key, database passwords
cp config/users.template.yaml config/users.local.yaml    # who may sign in, and their roles
cp .streamlit/secrets.toml.template .streamlit/secrets.toml          # sign-in provider, studio URL
cp .streamlit/secrets.toml .streamlit/secrets.prod.toml              # same, with the reports app URL
RB_ACTIVE_APP=private_banking docker compose up --build -d
```

- Studio: http://localhost:8501 · Reports (PROD): http://localhost:8502
- A database on the Docker host is `host.docker.internal`, e.g. `RB__DATABASES__PB_POSTGRES__HOST=host.docker.internal` in `.env`.
- Build the knowledge index once (and after knowledge changes):
  `docker compose exec studio python -m src.rag.build_index`
- Health: both containers answer `GET /_stcore/health` with `ok` (used by the Docker health check).

The images contain code and default configuration only. Customer folders are mounted: `config/`,
`knowledge/`, `reports/` (read-only in PROD), and named volumes hold logs, audit, exports and the index.

## 2. Sign-in and roles

Sign-in is **on** in Compose (`RB_AUTH_ENABLED`, default `true`) and **off** for local development
(`auth.enabled: false` in `config/settings.yaml`), where everyone acts as admin under a typed name.

1. Register ReportBox with an OpenID Connect provider (Google, Microsoft Entra ID, Okta, Auth0...).
   Redirect URL: `<app URL>/oauth2callback`, one for the studio and one for the reports app.
2. Put the client id and secret in `.streamlit/secrets.toml` and `secrets.prod.toml` (never commit them).
3. List users in `config/users.local.yaml`:

| Role | May |
|---|---|
| viewer | Run approved catalog reports in the reports app |
| requester | Ask for new reports in the studio; see their own open requests and the case log |
| approver | Approve or reject other people's SQL and reports; save reports to the catalog |
| admin | Everything, plus the Admin and Setup pages |

An exact email wins over its domain (`domains: {acme.com: requester}`); others get `auth.default_role`
(empty: no access). With `auth.separate_duties: true` (default) nobody approves a request they started;
the workflow enforces it (`RB-AUTH-003`), not only the screen. Approvals and runs record the signed-in email.

## 3. Hosting in the cloud

Any container platform works (Azure Container Apps, AWS ECS/Fargate, Google Cloud Run, a VM with Compose).
What ReportBox needs from it today:

- **WebSockets and session affinity (sticky sessions)**: Streamlit keeps a live connection per browser tab.
- **One studio replica per customer.** Open authoring requests are held in the studio's memory until the
  next step of the roadmap moves them to PostgreSQL; a second replica would not see them, and a restart
  drops requests still waiting for approval (delivered reports, the catalog and logs are on disk and survive).
- **Persistent volumes** for `config/`, `knowledge/`, `reports/`, `logs/`, `audit/`, `exports/`, `vector_store/`.
- **Secrets** from the platform's secret store as environment variables, plus the two `secrets*.toml` files.
- **HTTPS** in front of both apps; the redirect URLs in the provider and `secrets*.toml` must use it.
- **Outbound access** from the containers to the customer's database (allow the platform's outbound IP).

## 4. Product readiness: where we are

| Step (Phase 1) | Status |
|---|---|
| Container images (studio, PROD without LLM) and Compose | Done (`Dockerfile`, `docker-compose.yml`) |
| Sign-in (OIDC), roles, separation of duties, review queue | Done (`src/auth.py`, `src/ui/access.py`) |
| Open requests and logs in PostgreSQL (restart-safe, more than one replica) | Next |
| Secrets from a cloud secret manager; database password entered once in the UI, stored encrypted | Planned |
| One-command deployment of a new customer (infrastructure as code) | Planned |
| Usage limits per customer; backups, error alerts, uptime check | Planned |
