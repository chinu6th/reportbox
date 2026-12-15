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

## 3. Hosting in the cloud (one VM with Docker)

Today ReportBox runs best on **one virtual machine** with Docker Compose: open requests live in the studio's
memory and its files live on disk, so it must not be moved or copied around by a container service. Any
provider works (Azure, AWS, Google Cloud, DigitalOcean, Hetzner). What you get:

```
browser ──HTTPS──► studio.example.com  ──► Caddy ──► studio container ──┐
                   reports.example.com ──►       └─► reports container ─┴─► PostgreSQL (container or managed)
```

### 3.1 Create the VM and the names

1. Create an **Ubuntu 24.04** VM: 2 vCPU, 4 GB memory, 30 GB disk. In the provider's firewall (network
   security group) allow only ports **22, 80 and 443**.
2. Give it a fixed (static) public IP address.
3. In your domain's DNS add two **A records** pointing at that IP, e.g. `studio.example.com` and
   `reports.example.com`. HTTPS, and therefore sign-in, needs real names.

### 3.2 Prepare the VM (once)

```bash
ssh <user>@<vm-ip>
git clone -b dev https://github.com/chinu6th/reportbox.git ReportBox
cd ReportBox
bash deploy/setup_vm.sh        # Docker, firewall, automatic security updates
exit                           # log in again so 'docker' works without sudo
```

From your own computer, copy the secrets (never through GitHub):

```powershell
scp .env <user>@<vm-ip>:ReportBox/.env
```

On the VM, remove Windows line endings from it once: `sed -i 's/\r$//' .env`.

### 3.3 Settings on the VM

Add to `ReportBox/.env` on the VM (`nano .env`):

```bash
COMPOSE_FILE=docker-compose.yml:docker-compose.cloud.yml
COMPOSE_PROFILES=db                       # remove if you use a managed database
STUDIO_DOMAIN=studio.example.com
REPORTS_DOMAIN=reports.example.com
RB_ACTIVE_APP=private_banking
RB__DATABASES__PB_POSTGRES__HOST=db       # or the managed database's host name
RB__DATABASES__PB_POSTGRES_ADMIN__HOST=db
```

Sign-in is **required** on the internet (otherwise anyone could read your data and use your LLM key):

1. Register an OAuth app with Google or Microsoft. Redirect URLs:
   `https://studio.example.com/oauth2callback` and `https://reports.example.com/oauth2callback`.
2. `cp .streamlit/secrets.toml.template .streamlit/secrets.toml`, fill in the client id and secret, a long
   random `cookie_secret` (`openssl rand -hex 32`) and `redirect_uri = "https://studio.example.com/oauth2callback"`.
3. `cp .streamlit/secrets.toml .streamlit/secrets.prod.toml` and change its `redirect_uri` to the reports name.
4. `cp config/users.template.yaml config/users.local.yaml` and list the people and their roles.

### 3.4 Database

**PostgreSQL container on the VM** (`COMPOSE_PROFILES=db`). Export from the current database
(`pg_dumpall -U postgres --roles-only -f roles.sql` and
`pg_dump -U postgres -d postgres -n public -Fc -f reportbox_data.dump`), copy both files to the VM with
`scp`, then:

```bash
docker compose up -d db
docker compose exec -T db psql -U postgres < roles.sql          # "role postgres already exists" is fine
docker compose cp reportbox_data.dump db:/tmp/data.dump
docker compose exec db pg_restore -U postgres -d postgres --no-owner /tmp/data.dump
rm roles.sql reportbox_data.dump
```

Nightly backups (kept 14 days in `backups/`): `crontab -e` and add
`30 2 * * * cd $HOME/ReportBox && bash deploy/backup_db.sh`. Copy them off the VM from time to time.

**Managed database** (Azure Database for PostgreSQL, AWS RDS...): restore the same files with `psql` and
`pg_restore` against it, allow the VM's IP in its firewall, require SSL, and set the `..._HOST` lines above to
its host name. Backups are then the provider's.

### 3.5 Start

```bash
docker compose up --build -d
docker compose exec studio python -m src.rag.build_index    # once, and after knowledge changes
docker compose ps                                            # all Up / healthy
```

Open `https://studio.example.com` and `https://reports.example.com`. The first visit can take a minute while
Caddy obtains the certificates.

### 3.6 Run it

| Task | Command (in `~/ReportBox`) |
|---|---|
| Update to the latest code | `git pull && docker compose up --build -d` |
| Logs | `docker compose logs -f studio` (or `prod`, `caddy`, `db`) |
| Restart | `docker compose restart studio` |
| Uptime check (external monitor) | `https://reports.example.com/_stcore/health` answers `ok` |

Things to know:

- A restart or update drops authoring requests still **waiting for approval** (they live in memory until the
  next roadmap step). Delivered reports, the catalog, logs and audit are kept. Update when no one is mid-review.
- Run **one** studio container. Container services (Container Apps, Cloud Run, ECS) come after the move of
  request state to PostgreSQL.
- `config/`, `knowledge/` and `reports/` are folders on the VM: back them up with the database.

## 4. Product readiness: where we are

| Step (Phase 1) | Status |
|---|---|
| Container images (studio, PROD without LLM) and Compose | Done (`Dockerfile`, `docker-compose.yml`) |
| Cloud VM: HTTPS, database container, firewall, backups | Done (`docker-compose.cloud.yml`, `deploy/`) |
| Sign-in (OIDC), roles, separation of duties, review queue | Done (`src/auth.py`, `src/ui/access.py`) |
| Open requests and logs in PostgreSQL (restart-safe, more than one replica) | Next |
| Secrets from a cloud secret manager; database password entered once in the UI, stored encrypted | Planned |
| One-command deployment of a new customer (infrastructure as code) | Planned |
| Usage limits per customer; backups, error alerts, uptime check | Planned |
