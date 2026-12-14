# Docker Compose

Compose runs eight services:

- `vllm` is a local OpenAI-compatible model server on host port `VLLM_PORT` (default 8000).  
- `mineru` is the PDF parser service (MinerU 4.2 `mineru-api`: Basic tier on the CPU stack; Standard with its VLM on the GPU stack, which also serves Advanced) on internal network port 8000. It is only on that internal network, so it is never published to the host; the host scripts use a separately run container (see [parser.md](parser.md)). The CPU stack builds `bioparser-mineru:cpu`, the GPU stack `bioparser-mineru:gpu`, from the same Dockerfile.  
- `redis` is the job queue on port 6379 (accessed inside the Docker network using `redis:6379`).  
- `postgres` is a Postgres 18 database on the internal network (`postgres:5432`), with its data on the `postgres-data` volume. It is not published to the host. Job records live here.  
- `migrate` runs `bioparser-migrate` from its own image (`bioparser-migrate`). It logs in as the `bioparser` superuser, upgrades the schema, creates the `bioparser_app` login with the password in `secrets/postgres_app_password`, and grants that login use of the tables. It then exits. `docker compose up` runs it again on the next start. An already current database is left as it is, and an existing `postgres-data` volume gains `bioparser_app` on that run. Removing the volume recreates the cluster. `POSTGRES_USER` stays `bioparser`.  
- `bioparser` is FastAPI on host port `BIOPARSER_PORT` (default 8080). It starts after `migrate` has exited successfully. The API process does not migrate.  
- `parser-worker` consumes the `parse` queue and sends `mineru` jobs to the `mineru` service. It is not published to the host, and the same image `bioparser-parser-worker` serves the CPU and GPU stacks.  
- `extractor-worker` consumes the `extract` queue. It is not published to the host. Both stacks build `bioparser-extractor-worker` from `docker/extractor-worker.Dockerfile`. It calls the `vllm` service. The model is not in this image.  

`docker-compose.logging.yml` adds five services for central logs. The `COMPOSE_FILE` lines in `.env.example` include it:

- `alloy` reads the output of every container in this Compose project through `docker-api` and sends it to Loki.  
- `docker-api` is the only container with the Docker socket. It passes on the few read-only Docker API calls that Alloy and `container-status` need and refuses everything else. It is built from source: `docker/socket-proxy.Dockerfile`.  
- `container-status` logs the state and the health check result of each container in this Compose project, and each start, exit and out of memory kill. The uptime panels in Grafana read these lines. It is built from `docker/container-status.Dockerfile`.  
- `loki` stores the logs on the `loki-data` volume for `LOKI_RETENTION_PERIOD` (default 7 days). Only Alloy and Grafana can reach it.  
- `grafana` shows them on host port `GRAFANA_PORT` (default 3000), user `admin`. It loads only the Loki plugins; to add another data source, remove its plugin from `GF_PLUGINS_DISABLE_PLUGINS` in `docker-compose.logging.yml`. It logs only its own warnings and errors (`GF_LOG_LEVEL`).

`docker-compose.traefik.yml` adds an encrypted reverse proxy with HTTP Basic Authentication in front of the API:

- `traefik` terminates TLS/HTTPS on host port `TRAEFIK_HTTPS_PORT` (default 443), limits the request rate of each client IP address, enforces Basic Authentication (users from the file in `TRAEFIK_USERS_FILE`, which you make; the repository ships none), and routes internally to `http://bioparser:8080`. Plain HTTP is disabled so credentials never travel unencrypted. It runs as unprivileged user `65534:65534` (`nobody`), uses file-based configuration (`docker/traefik/bioparser.yml`), and requires no Docker socket access.

The README has the default install and start commands. This page covers env vars, secrets, networking, logs, HTTPS, and `scripts/test_prompt.py`.

## Environment

vLLM reads the model id from `VLLM_MODEL`. If that variable is empty, the `vllm` container exits immediately with an error like `Repo id must use alphanumeric chars ...: ''`.

```sh
cp .env.example .env
```

Required:

`COMPOSE_FILE`: Compose configuration preference, e.g. `docker-compose.yml:docker-compose.gpu.yml` (GPU) or `docker-compose.yml:docker-compose.cpu.yml` (CPU). Do not add `docker-compose.dev.yml` here. `bash bioparser-compose` appends it for one run.  
`VLLM_MODEL`: Hugging Face repo id, default `bioparser/bioparser-qwen3.5-4b-b4v6` (set in `.env.example`; private repo requiring a Hugging Face read token in `secrets/hf_token`).  
`VLLM_PORT`: host port for vLLM (default `8000`).  
`BIOPARSER_PORT`: host port for the API (default `8080`).  

The passwords, the API key and the Hugging Face token are files, not variables: see [Secrets](#secrets).

Optional:

`BIOPARSER_SECRETS_DIR`: the directory of the secret files (default `./secrets`). The script in [Secrets](#secrets) writes to the same directory.  
`BIOPARSER_MINERU_TIER`: MinerU parse tier for the parser worker (CPU stack `basic`; GPU stack default `standard`, or `advanced`). See [docs/parser.md](parser.md).  
`BIOPARSER_PARSE_TIME_LIMIT_SECONDS`: the worker's limit for one parse (default `1800`). The client is given 30 seconds less than this, queue time included.  
`MINERU_API_TASK_TIMEOUT`: MinerU's own limit for one parse, queue time not counted (image default `3900`). It must be higher than the client's wait. A parse that reaches it makes `mineru-api` refuse all work until the container restarts. See [docs/parser.md](parser.md).  
`MINERU_API_CONCURRENCY`: how many parse jobs the `mineru` service runs at once (default `1`); more wait in its queue. Each running job needs its own memory, so raise the `mineru` `mem_limit` in the overlay with it.  
`BIOPARSER_EXTRACT_SAMPLES`: sampled consensus passes for the default extraction path. Unset in `.env.example` so the GPU overlay defaults to `8` (with `BIOPARSER_EXTRACT_MIN_VOTES=5`) and the CPU overlay defaults to `0` (single-pass greedy fast path).  
`BIOPARSER_EXTRACT_MIN_VOTES`: minimum supporting samples per value when `BIOPARSER_EXTRACT_SAMPLES > 0` (default `5`).  
`BIOPARSER_EXTRACT_DECISION_THRESHOLD`: `P("no")` cutoff above which a block is skipped without generation (default `0.75`).  
`VLLM_DTYPE`, `VLLM_MAX_MODEL_LEN`, `VLLM_MAX_NUM_SEQS`, `VLLM_GPU_FRACTION`: vLLM serving overrides (GPU defaults: `bfloat16`, `32768`, `8`, `0.55`; CPU defaults: `bfloat16`, `16384`, `1`).  

With `docker-compose.logging.yml`:

`GRAFANA_PORT`: host port for Grafana (default `3000`).  
`LOKI_RETENTION_PERIOD`: how long Loki keeps logs (default `168h`, 7 days).  

With `docker-compose.traefik.yml`:

`TRAEFIK_BIND_ADDRESS`: host interface to bind Traefik to (default `127.0.0.1` for loopback). Set to `0.0.0.0` to expose to the LAN.  
`TRAEFIK_HTTPS_PORT`: host port for HTTPS (default `443`). Plain HTTP is disabled so credentials are never sent unencrypted.  
`TRAEFIK_LOG_LEVEL`: log verbosity for Traefik (default `INFO`).  
`TRAEFIK_USERS_FILE`: required. Path to the Basic Auth users file you made (see below). Compose refuses to start Traefik while it is empty.  

Inside Compose, the extractor worker uses `BIOPARSER_VLLM_BASE_URL=http://vllm:8000/v1`, and the parser worker uses `BIOPARSER_MINERU_BASE_URL=http://mineru:8000`. On the host, `scripts/test_prompt.py` should use `http://localhost:8000/v1` (the default in `.env.example`).

Weights cache on the host at `~/.cache/huggingface` (or `%USERPROFILE%/.cache/huggingface` on Windows; override with `HF_CACHE_DIR`).

The `vllm` service sets `VLLM_NO_USAGE_STATS=1`. Without it, the GPU image of vLLM sends a usage report to `stats.vllm.ai` at start and then one every 10 minutes: hardware, cloud provider, model architecture and engine settings. vLLM counts only the value `1`.

## Secrets

`.env` holds no password, key or token. Each secret is a file in `secrets/`, which Git and the image build ignore. Compose mounts the file as a [Docker secret](https://docs.docker.com/compose/how-tos/use-secrets/) in `/run/secrets/`, only in the services that use it. `docker inspect`, the environment and the command lines show no secret.

Make the files before the first start, in the directory that holds `docker-compose.yml`:

```sh
python3 scripts/generate_secrets.py
```

The script writes a random value of 64 hex digits to each file that does not exist. It does not change a file that exists. Your own value must be printable ASCII without spaces, double quotes or backslashes.

The script writes to the directory that Compose reads: `BIOPARSER_SECRETS_DIR` from the shell, else its last value in `.env`, else `./secrets`. In `.env`, write a literal path without `$` or `\`. Git and the image build ignore only `./secrets`. Put another directory outside the checkout. One such directory can serve many Git worktrees. The commands on this page use `secrets/`. If you set `BIOPARSER_SECRETS_DIR`, replace `secrets/` with your directory.

| File | Services |
|---|---|
| `redis_password` | `redis`, `bioparser`, `parser-worker`, `extractor-worker` |
| `postgres_password` | `postgres`, `migrate`: the `bioparser` superuser |
| `postgres_app_password` | `migrate`, `bioparser`, `parser-worker`, `extractor-worker`: the `bioparser_app` login |
| `bioparser_api_key` | `bioparser`: the key that clients send in `X-API-Key` |
| `grafana_admin_password` | `grafana`: the password of the user `admin` |
| `hf_token` | `vllm`: your Hugging Face read token for private or gated models such as `bioparser/bioparser-qwen3.5-4b-b4v6`. An empty file: no token |

The directory has mode `0700`: only you and root can open it. The script gives each file mode `0644` at each run, because Compose bind-mounts the file with its host mode and the services run as other users. Redis gets its password on stdin, not as an argument. The API and the workers read their files with pydantic-settings (`secrets_dir`).

**Rotate a secret.** Delete its file and run the script again. Then recreate the services in the table, for example `docker compose up -d --force-recreate redis bioparser parser-worker extractor-worker`. A running container keeps the old file. Postgres and Grafana keep their password in their volume. Set the new password in them too:

```sh
docker compose up -d --wait --force-recreate postgres
docker compose exec -T postgres psql -U bioparser -d bioparser -v ON_ERROR_STOP=1 <<'SQL'
\set password `cat /run/secrets/postgres_password`
ALTER ROLE bioparser PASSWORD :'password';
SQL
docker compose up -d --force-recreate migrate
docker compose exec -T grafana grafana cli --homepath /usr/share/grafana admin reset-admin-password --password-from-stdin < secrets/grafana_admin_password
```

**A stack with passwords in `.env`.** Before you run the script, write each old value from `.env` to its file: `REDIS_PASSWORD` to `secrets/redis_password`, `POSTGRES_PASSWORD` to `secrets/postgres_password`, `POSTGRES_APP_PASSWORD` to `secrets/postgres_app_password`, `BIOPARSER_API_KEY` to `secrets/bioparser_api_key`, `GRAFANA_ADMIN_PASSWORD` to `secrets/grafana_admin_password` and `HF_TOKEN` to `secrets/hf_token`. Do not copy an empty value: the script makes a new one. Then remove those lines from `.env`. If `postgres_password` gets a new value, do the `psql` steps above, or `migrate` cannot log in. vLLM no longer reads the token of `hf auth login`: copy that token to `secrets/hf_token`.

`tests/test_compose_stack.py` starts the stack with new secrets, without `mineru`, `vllm` and the log services. The workers can start without `mineru` and `vllm`: they call those services only before they claim a job. The test checks `docker inspect`, `/proc`, the logs, the image layers and the rotation steps above. It needs the Docker daemon and `BIOPARSER_TEST_COMPOSE_STACK=1`. GitHub CI runs it after a change to the Compose files, the Dockerfiles or the secret code.

## Start

All services are included in the Compose stack. `migrate` starts after `postgres` is healthy, upgrades the database, creates `bioparser_app`, and exits. The API container starts only after that exit and after `redis` and `postgres` are healthy. The parser worker starts after `mineru`, `redis`, `postgres`, and `migrate`. The extractor worker starts after `vllm`, `redis`, `postgres`, and `migrate`. MinerU's check passes once its models are loaded. The first model download can take several minutes (vLLM's health-check `start_period` is 180s for GPU and 600s for CPU).

```sh
docker compose up --build
curl localhost:8080/health
```

`bash bioparser-compose up` starts this same stack plus the dev overlay. Port 8080 still serves the UI that was built into the API image. That copy does not pick up frontend edits. Use port 5173 for UI work.

Stop with `Ctrl+C`, or `docker compose down`. Stop the dev overlay with `bash bioparser-compose down`.

## Dev overlay

`bioparser-compose` at the repository root is a wrapper for `docker compose`. `bash bioparser-compose up` appends the dev file for that run only. A `COMPOSE_FILE` already set in the shell wins. Otherwise the last literal `COMPOSE_FILE` assignment in the env file wins. A `$` or `\` in that value is an error. Set `COMPOSE_FILE` in the shell when the list is built from other variables. `--env-file` replaces `.env`. `-f` adds the dev file as another `-f`. It does not edit `.env`. GPU or CPU and logging stay whatever that value already selects. `docker-compose.dev.yml` is not part of the default `COMPOSE_FILE`. The same wrapper applies to the other Compose commands, so `bash bioparser-compose down` includes the dev services. Arguments are passed through unchanged.

```sh
bash bioparser-compose up
```

The overlay reloads the code under edit. MinerU, vLLM, Postgres, Redis, Loki, Alloy, Grafana, docker-api, container-status, and Traefik stay on their built images. Reloading MinerU or vLLM reloads the models.

- `frontend` is the Vite dev server from `docker/frontend.Dockerfile` (the Node pin in `.nvmrc`, the same pin as the `ui` stage in `docker/api.Dockerfile`). Open `http://localhost:5173/ui/`. It publishes `127.0.0.1:5173`, runs as the image user `node`, and mounts `./frontend/src`, `index.html`, and `vite.config.ts` read-only. Dependencies are installed in the image. `npm ci` runs when that image is built. A dependency change needs a rebuild. It shares an internal network with the API only. `VITE_GRAFANA_URL` is `http://localhost:` plus `GRAFANA_PORT` (3000 when that is unset). A save that replaces `index.html` or `vite.config.ts` with a new file can leave the container on the old one. Save those two in place, or restart `frontend`.
- `frontend/vite.config.ts` proxies `/api` and `/ready` to `BIOPARSER_DEV_API_ORIGIN`, which defaults to `http://127.0.0.1:8080`, so `npm run dev` on the host is unchanged. The dev file sets `http://bioparser:8080`, because `127.0.0.1` inside the `frontend` container is that container.
- `bioparser`, `parser-worker`, `extractor-worker`, and `migrate` build a dev stage of their own Dockerfile. That stage is not the last one, so a build without a target stays the production image. Each dev stage reads `/src` ahead of the package installed in the image. The overlay only mounts `./src` there.
- The API dev stage runs Uvicorn `--reload` and restarts when a Python file under `./src` changes. The worker dev stages install the `dev-reload` group (`watchfiles`) on the production virtualenv and restart `python -m bioparser.worker.parse` and `python -m bioparser.worker.extract` when any file under `./src` changes. A worker reload stops the running job after 5 seconds and that job is run again. Waiting for it to finish is not useful during local editing. The production stages and the OKD images do not install that group. The workers stay on the internal network.
- The migrate dev stage runs once and exits. It is not wrapped in a watcher.

Port 8080 still serves the UI that was built into the API image. That copy does not pick up frontend edits. Use port 5173 for UI work.

## Logs

Open `http://localhost:3000` and log in as `admin`. The home page is the **BioParser overview** dashboard: the state and uptime of each service, container starts, crashes, out of memory kills, failed health checks, and errors per service. Three more dashboards show all log lines (**BioParser logs**), the parse and extract stages and the API (**BioParser jobs and API**), and the HTTPS entry (**BioParser Traefik**). Their files are in `docker/grafana/provisioning/dashboards/`. Grafana picks up changes to these files within 30 seconds; changes made in the Grafana UI cannot be saved. [logs-quick-guide.md](logs-quick-guide.md) explains each dashboard.

All panels come from log lines. No service publishes metrics. The state and uptime panels read the lines of `container-status`. Every 5 seconds it reads the Docker events, and every 60 seconds the list of containers. It writes one JSON line for each container and for each event.

**Drilldown → Logs** lists the services and their log volume. It lists only the services that wrote lines in its time range, so it opens on the last 7 days, the time Loki keeps logs: some services write lines almost only when they start. `docker/grafana/provisioning/plugins/logs-drilldown.yaml` sets this range. Grafana must install the plugin before it reads this file, so `GF_PLUGINS_PREINSTALL_SYNC` names it. **Explore** takes LogQL queries, for example:

```logql
{service_name="bioparser"}                                      # API lines
{service_name=~".+"} | detected_level=~"error|critical|fatal"   # errors from every service
{service_name="bioparser"} | json | status_code >= 500          # failed requests
```

Lines are stored exactly as the services wrote them. BioParser's own code writes JSON, so `| json` turns keys such as `level`, `logger`, `status_code` and `checksum` into fields to filter on. The only labels are `service_name` (the Compose service) and `container`.

`docker compose logs` still works: Docker keeps its own copy. Alloy looks for new containers every 15 seconds. A container that exits sooner, such as `migrate` on a fast start, can have no lines in Loki; read them with `docker compose logs migrate`. `container-status` still logs its exit code.

The Docker socket gives full control of Docker, and so of the host. Only `docker-api` mounts it, and it accepts requests only on the internal network `docker-api`. From `alloy` it accepts only the calls that list containers, inspect them and read their logs. `container-status` gets a shorter list from its `socket-proxy.allow.get` label: the container list and the events. To read these labels, `docker-api` finds its own container by name: `-proxycontainername=^${COMPOSE_PROJECT_NAME}-docker-api-1$`. Docker reads this name as a regular expression, and `^` and `$` stop a match with the container of another project. Alloy and `container-status` run as their own users with no capabilities. Loki has no login, so Loki and Alloy are only on the internal network `logs`, which the app containers are not on. To turn central logs off, remove `docker-compose.logging.yml` from `COMPOSE_FILE` and run `docker compose up -d --remove-orphans`.

## HTTPS and Traefik

`docker-compose.traefik.yml` runs Traefik as an encrypted reverse proxy with HTTP Basic Authentication in front of the API.

The repository ships no users and no default password. Before you enable Traefik, make the users file (`docker/traefik/users`, which Git ignores) and point `TRAEFIK_USERS_FILE` at it:

```sh
htpasswd -nbB <name> '<password>' > docker/traefik/users
# without htpasswd on the host:
docker run --rm httpd:2.4-alpine htpasswd -nbB <name> '<password>' > docker/traefik/users
chmod 644 docker/traefik/users   # Traefik runs as uid 65534 and must read it
```

```sh
TRAEFIK_USERS_FILE=./docker/traefik/users
```

Then append `:docker-compose.traefik.yml` to `COMPOSE_FILE` in `.env`:

```sh
COMPOSE_FILE=docker-compose.yml:docker-compose.gpu.yml:docker-compose.logging.yml:docker-compose.traefik.yml
```

When started:

- Traefik binds to `TRAEFIK_BIND_ADDRESS` (default `127.0.0.1` for loopback security) on HTTPS port `TRAEFIK_HTTPS_PORT` (default 443). Plain HTTP is disabled so credentials are never transmitted unencrypted.
- All requests require HTTP Basic Authentication. Traefik reads the users from the Compose secret `traefik_users` (`/run/secrets/traefik_users`), which comes from `TRAEFIK_USERS_FILE` (format: `name:bcrypt_hash`, one line per user). Add a user with `htpasswd -nbB <name> '<password>' >> docker/traefik/users`, then run `docker compose up -d --force-recreate traefik`.
- Traefik limits the requests from each client IP address. A client can send 20 requests at one time. After that, Traefik accepts 20 requests each second. It answers the other requests with `429 Too Many Requests` and a `Retry-After` header (in seconds). The limit runs before Basic Authentication, and it also limits password tries. The values are `burst`, `average` and `period` of the `bioparser-ratelimit` middleware in `docker/traefik/bioparser.yml`. Traefik loads a changed file without a restart.
- Traefik takes the client address from the TCP connection, not from `X-Forwarded-For`. If a proxy or a NAT in front of Traefik hides the client addresses, these clients share one limit. With the default `TRAEFIK_BIND_ADDRESS=127.0.0.1`, Docker forwards all local connections from one address. By default, rootless Docker also does not keep the client addresses. In these two cases, all clients share one limit. Traefik keeps the counters in memory, and a restart of Traefik clears them.
- Traefik deletes each request header with a character other than a letter, a digit or a dash in its name, for example `X_Api_Key`. It answers `400 Bad Request` to a path with an encoded `/`, `\`, `;`, `%`, `?`, `#` or null character, for example `%2F`. Some servers read `X_Api_Key` as `X-Api-Key`, and uvicorn decodes `%2F`: then Traefik and the API read a different header or path. The flags are in `docker-compose.traefik.yml`, and the OpenShift Traefik has the same settings.
- HTTPS connections are encrypted with TLS and routed internally across the `edge` network to `http://bioparser:8080`.
- Direct plain HTTP to the API remains accessible on loopback (`http://127.0.0.1:8080`), without the rate limit.
- Through Traefik, `/api/*` needs both the Traefik user and the `X-API-Key` header. The default Traefik user is public, so the API key is the lock that matters on a LAN.
- By default, Traefik generates an internal self-signed TLS certificate (`TRAEFIK DEFAULT CERT`) regenerated on restart, so encrypted connections work immediately without external domain setup. To use custom certificates, define a `tls.certificates` block in `docker/traefik/bioparser.yml` and mount your cert files.
- Note: On rootless Docker hosts, binding privileged host ports below 1024 requires setting `TRAEFIK_HTTPS_PORT=8443` in `.env` (or configuring `net.ipv4.ip_unprivileged_port_start=0`).
- On Docker Desktop for Windows, dynamic file watcher changes may require running `docker compose restart traefik` after modifying `docker/traefik/bioparser.yml`.

Testing unauthenticated request (returns 401 Unauthorized):

```sh
curl -k https://localhost/health
```

Testing with Basic Authentication:

```sh
curl -k -u '<name>:<password>' https://localhost/health
# Returns {"status":"ok"}
```

(or `curl -k -u '<name>:<password>' https://localhost:8443/health` if `TRAEFIK_HTTPS_PORT=8443` is configured in `.env`).

Traefik uses file-based configuration (`docker/traefik/bioparser.yml`), runs as unprivileged user `65534:65534` (`nobody`), and does not mount the Docker socket, keeping the container isolated with dropped capabilities (`cap_drop: [ALL]`) and `read_only: true`.

### Automated TLS with ACME / Let's Encrypt

When BioParser is assigned a domain name, layer one of the two optional ACME overlays **after** `docker-compose.traefik.yml` so Traefik automatically obtains and renews public TLS certificates and persists them in the `traefik-acme` Docker volume (`/letsencrypt/acme.json`, mode `0600`):

- **HTTP-01 challenge (`docker-compose.traefik-acme.yml`)** — for servers reachable on public ports 80 and 443. Port 80 (`TRAEFIK_HTTP_PORT`, default `80`) only serves ACME `/.well-known/acme-challenge/` requests and permanently redirects (`301`) everything else to HTTPS; no API or Basic Auth traffic is served over plain HTTP.
- **DNS-01 challenge (`docker-compose.traefik-acme-dns.yml`)** — for servers behind a firewall/VPN or whenever port 80 must stay closed. Validates domain ownership via DNS TXT records using any Traefik/lego DNS provider (`cloudflare`, `hetzner`, `route53`, `digitalocean`, etc.).

Both overlays require `TRAEFIK_DOMAIN`, `TRAEFIK_ACME_EMAIL`, and `TRAEFIK_USERS_FILE`. Set `TRAEFIK_BIND_ADDRESS=0.0.0.0` when exposing Traefik beyond loopback. Test with Let's Encrypt staging first so you do not hit production rate limits:

```sh
TRAEFIK_BIND_ADDRESS=0.0.0.0
TRAEFIK_DOMAIN=bioparser.example.com
TRAEFIK_ACME_EMAIL=ops@example.com
# Test against staging first, then remove this line and recreate the traefik-acme volume for production:
TRAEFIK_ACME_CASERVER=https://acme-staging-v02.api.letsencrypt.org/directory
```

#### Option A: HTTP-01 (`docker-compose.traefik-acme.yml`)

```sh
COMPOSE_FILE=docker-compose.yml:docker-compose.gpu.yml:docker-compose.logging.yml:docker-compose.traefik.yml:docker-compose.traefik-acme.yml
```

Start and build the Traefik ACME image (`docker/traefik-acme.Dockerfile` pre-creates `/letsencrypt` owned by `65534:65534` mode `0700` so Traefik stays non-root and read-only):

```sh
docker compose up -d --build traefik
```

#### Option B: DNS-01 (`docker-compose.traefik-acme-dns.yml`)

1. Copy `docker/traefik-acme/dns.env.example` to `docker/traefik-acme/dns.env` (gitignored).
2. Store your DNS provider API token(s) as files inside `docker/traefik-acme/dns-secrets/` (gitignored, readable by uid `65534`, e.g. `chmod 644`) and reference them in `dns.env` via lego's `*_FILE` variables (for example `CF_DNS_API_TOKEN_FILE=/run/secrets/acme-dns/cf_dns_api_token`). No provider secret is stored in `.env` or container environment variables.
3. Configure `.env`:

```sh
COMPOSE_FILE=docker-compose.yml:docker-compose.gpu.yml:docker-compose.logging.yml:docker-compose.traefik.yml:docker-compose.traefik-acme-dns.yml
TRAEFIK_ACME_DNS_PROVIDER=cloudflare
TRAEFIK_ACME_DNS_ENV_FILE=./docker/traefik-acme/dns.env
# Optional delay before TXT propagation checks (e.g. 30s):
# TRAEFIK_ACME_DNS_DELAY=0s
```

4. Start Traefik:

```sh
docker compose up -d --build traefik
```

> **Note:** On OpenShift/OKD, TLS certificates are already provisioned automatically by the cluster's edge Route; these ACME overlays are only for Docker Compose deployments.

## Test prompt

`scripts/test_prompt.py` sends one prompt to vLLM. It does not go through the FastAPI app. Needs [uv](https://docs.astral.sh/uv/) and Python 3.13 on the host (`uv sync`).

With Compose vLLM published on localhost:8000:

```sh
uv run python scripts/test_prompt.py "Say hello in one sentence"
uv run python scripts/test_prompt.py --help
uv run python scripts/test_prompt.py "Summarize this" --system-prompt "Be brief" --temperature 0.0 --max-tokens 256
```

Override the URL if needed:

```sh
BIOPARSER_VLLM_BASE_URL=http://localhost:8000/v1 uv run python scripts/test_prompt.py "Hello"
```

If vLLM is still loading, the script exits with a short message instead of a connection traceback. Wait until `curl http://127.0.0.1:8000/health` succeeds, then retry.
