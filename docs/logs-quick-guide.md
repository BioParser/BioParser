# BioParser logs: quick guide

Dec 11, 2026

Every BioParser container sends its logs to one place. You read and search them in Grafana at http://localhost:3000, and Loki keeps them for 7 days. The `container-status` service also logs the state of each container. Grafana uses these lines to show uptime, crashes and restarts. No service publishes metrics: every panel reads log lines.

Alloy, Loki and Grafana share the `logs` network, so the app containers cannot reach Loki.

## Quick Start

1. Make your config file, if you do not have one yet: `cp .env.example .env`
2. Make the secret files, if you do not have them yet: `python3 scripts/generate_secrets.py`. The Grafana password is in `secrets/grafana_admin_password`.
3. Check that `COMPOSE_FILE` in `.env` ends with `:docker-compose.logging.yml`. An `.env` made before this change does not: add it to the end of your line, and copy the `GRAFANA_*` and `LOKI_*` lines from `.env.example`.
4. Start everything: `docker compose up -d --build`
5. Check the state with `docker compose ps`. After 1 to 2 minutes, the STATUS of `loki`, `grafana` and `container-status` shows `(healthy)`, and `alloy` and `docker-api` show `Up`.

## Open Grafana

On your own machine, open http://localhost:3000 and log in as `admin` with the password from `secrets/grafana_admin_password`.

Grafana listens only on `127.0.0.1`, so other computers cannot open it. If the stack runs on a remote GPU server, open an SSH tunnel from your laptop and keep it running:

```sh
ssh -N -L 3000:localhost:3000 you@gpu-server
```

Then open http://localhost:3000 on your laptop.

## Open Grafana on OpenShift

On OpenShift, Grafana has no Route. Log in with `oc login`, then forward the port through the Kubernetes API, and keep the command running. In a fork, use your own project:

```sh
oc port-forward -n biogpt-ohtu-s2026 deployment/grafana 3000:3000
```

Open http://localhost:3000 and log in as `admin` with the password of the key `GRAFANA_ADMIN_PASSWORD` in `bioparser-secret` (the file `grafana_admin_password` in your folder of OpenShift secrets).

On OpenShift, each start of the Grafana pod makes a new Grafana database. The data sources, the dashboards and the admin password come from the repository and the Secret. Changes in the Grafana UI are lost at the next start, for example a user, a changed password or a dashboard that you saved in the UI. Add a dashboard as a JSON file in `docker/grafana/provisioning/dashboards/`. To change the admin password, change the Secret and restart Grafana: see [manifests/README.md](../manifests/README.md#logs-loki-alloy-and-grafana).

On OpenShift, `container-status` reads the pods of the namespace from the Kubernetes API, not the Docker API, and writes the same lines. The panels of **BioParser overview** are the same as in Compose, with these differences:

- A container is named after its Deployment, for example `bioparser-api-dep/bioparser-api`, and not after its pod. When a Deployment has more than one pod, the pod that runs and is ready stands for it.
- The health check result comes from the readiness probe. A container without a readiness probe has no health check result.
- A container that exits while its pod stays is a crash, also when the liveness probe made Kubernetes stop it. A deleted pod is not an exit: the new pod takes its place.
- The init containers (`wait-for-postgres`, `migrate` and `wait-for-api`) are not on the panels. While one of them fails, the main container of its pod shows `stopped`: read the lines of the init container in **BioParser logs**, for example `{service_name="migrate"}`.
- During a rollout, the pod that runs and is ready stands for the Deployment in the state panels. A new pod that crashes is still counted in **Crashes** and shown in **Container events**.
- A Deployment without a pod, for example after `oc scale --replicas=0`, is not on the panels.

## Dashboards

After login you land on **BioParser overview**. The **BioParser dashboards** links at the top open the other dashboards. Each panel has a description: put the pointer on the **i** next to its title.

| Dashboard | What it shows |
| --- | --- |
| **BioParser overview** | The state of each service now and over time, uptime, container starts, crashes, out of memory kills, failed health checks, errors and warnings per service, container events, and the newest errors. |
| **BioParser logs** | Log lines, errors and warnings per service, and all lines. Filter them with **Service** and **Line contains** at the top. |
| **BioParser jobs and API** | Parse and extract stages that finished or failed, with error codes and durations. MinerU and vLLM call times, vLLM tokens, waits for MinerU or vLLM, and API requests by status code and path. |
| **BioParser Traefik** | Requests at the HTTPS entry: status codes, refused logins, rate limits, response times, and the warnings and errors of Traefik. It is empty when `docker-compose.traefik.yml` is not in `COMPOSE_FILE`. |

**Follow one job:** open **BioParser jobs and API** and paste the job id into **Line contains** at the top. **Job lines** then shows the lines of the API and of the two workers for this job. A document checksum also works.

The **Service** list is read when the page opens, so reload the page to see a new service. To change a dashboard, edit its file in `docker/grafana/provisioning/dashboards/`. Grafana reads the change within 30 seconds. You cannot save changes in the Grafana UI.

## Uptime and container states

`container-status` reads the Docker events every 5 seconds and the list of containers every 60 seconds. It gets them from `docker-api`, and writes one JSON line for each container and for each event. The **BioParser overview** shows these states:

| State | Meaning |
| --- | --- |
| up | The container runs. Its health check passes, if it has one. |
| starting | The container runs, but its health check has not passed yet. |
| stopped | The container exited soon after a stop signal from Docker, for example after `docker compose stop`. Or a one-shot service such as `migrate` exited with code 0. Or the container did not start. |
| unhealthy | The health check of the container fails. |
| restarting | Docker starts the container again after an exit. |
| failed | The container exited without a stop signal from Docker, also with code 0. For example, vLLM exits with code 0 when its engine stops. Or Docker killed it at its memory limit. |

**Uptime** is the percentage of minutes in which a service was `up`. A minute without a `container-status` line does not count, for example while Docker or Loki was down. `migrate` runs once and then exits, so it has no uptime.

Exit code 137 means that the process got SIGKILL. Frequently, the cause is the memory limit (`mem_limit` in the Compose files). **Out of memory kills** counts these kills.

After a restart, `container-status` does not know the stop signals of earlier exits. For these exits, the exit code decides: 0, 130 (SIGINT) and 143 (SIGTERM) show `stopped`.

Alloy looks for new containers every 15 seconds. A container that exits sooner, such as `migrate`, can have no lines in Grafana. `container-status` still logs its exit code. Read the lines of the container with `docker compose logs migrate`.

## Search logs

**Browse:** in the left menu, open **Drilldown → Logs**. You see one row per service (`bioparser`, `mineru`, `vllm`, `redis` and the log services), each with a chart of how many lines it wrote. Click a service to read its lines and filter them by level.

Drilldown shows only the services that wrote lines in the time range. It opens on the last 7 days, the time Loki keeps logs, because `docker-api`, `loki` and an idle `extractor-worker` write lines almost only when they start. For the newest lines only, set a shorter range at the top right. `migrate` is usually not in the list: it exits before Alloy finds it (see Uptime and container states). The default range is in `docker/grafana/provisioning/plugins/logs-drilldown.yaml`.

**Search:** open **Explore**, choose the **Loki** data source, switch the editor to **Code**, paste a query and press **Run query**. Pick a short time range first (top right): small ranges are fast.

```logql
# All lines from the API
{service_name="bioparser"}

# Errors from every service
{service_name=~".+"} | detected_level=~"error|critical|fatal"

# API lines that contain a word, ignoring upper and lower case
{service_name="bioparser"} |~ "(?i)timeout"

# Lines that carry a document checksum, when a record has one
{service_name="bioparser"} | json | checksum="<sha256 of the file>"

# Failed requests
{service_name="bioparser"} | json | status_code >= 500

# The lines of one job in the API and in the two workers
{service_name=~"bioparser|parser-worker|extractor-worker"} |= "<job id>"

# Container exits, with their exit codes
{service_name="container-status"} | json | action="die"

# Errors per service in the last 5 minutes, at each point in time (shown as a graph)
sum by (service_name) (count_over_time({service_name=~".+"} | detected_level=~"error|critical|fatal" [5m]))
```

How to read a query:

- `{service_name="bioparser"}` picks lines by **label**. Labels are indexed, so this part is fast. There are only two labels: `service_name` (the Compose service) and `container`.
- `|= "word"` keeps the lines that contain the word, with the same upper and lower case. `|~ "(?i)word"` ignores the case.
- `| json` turns the JSON line into fields, such as `level`, `logger`, `msg`, `checksum` or `status_code`. After it, `| field = value` filters on a field.
- `detected_level` is the level Loki finds in each line, such as `info`, `warn`, `error` or `critical`. It is `unknown` when Loki cannot tell, for example for Redis lines.

## Log your own fields

To make a value searchable, log it as a field. Our logger writes every `extra` value and every `log_context` value into the JSON line:

```python
import logging

from bioparser.logging_config import log_context

logger = logging.getLogger(__name__)

logger.info("pdf parsed", extra={"pages": 12, "parser": "mineru"})

with log_context(job_id=job_id):  # every line inside gets job_id
    logger.info("parse started")
```

Then find it with `{service_name=~".+"} | json | pages > 50`. Do not use these field names: `name`, `msg`, `message`, `level`, `logger`, `timestamp`. Python's logging refuses some of them, and our JSON formatter drops the others without a warning.

Do not turn such values into Loki labels in `docker/alloy/config.alloy`. Every new label value makes a new stream, and many streams make Loki slow.

## Everyday tasks

| Task | How |
| --- | --- |
| Change your Grafana password | In Grafana: your profile → **Change password** |
| Reset a lost password | Write the new password to `secrets/grafana_admin_password`, then `docker compose exec -T grafana grafana cli --homepath /usr/share/grafana admin reset-admin-password --password-from-stdin < secrets/grafana_admin_password` |
| Keep logs longer, for example 14 days | Set `LOKI_RETENTION_PERIOD=336h` in `.env`, then run `docker compose up -d loki` |
| Read Docker's own copy of the logs | `docker compose logs -f bioparser` |
| See the container states in the terminal | `docker compose ps`, or the lines of `docker compose logs -f container-status` |
| Turn central logs off | Remove `:docker-compose.logging.yml` from `COMPOSE_FILE` in `.env`, then run `docker compose up -d --remove-orphans` |

## FAQ

| What you see | What to do |
| --- | --- |
| `bind source path does not exist` for a secret | Make the secret files: `python3 scripts/generate_secrets.py`. |
| Login fails after you changed `secrets/grafana_admin_password` | Grafana reads it only on its first start. Use the old password, or reset it (Everyday tasks). |
| Grafana shows no logs | Check the time range (top right). Run `docker compose ps`: `loki` must show `(healthy)` and `alloy` must show `Up`. Then read `docker compose logs alloy` for errors. |
| A new container has no logs yet | Wait 15 seconds. Alloy looks for new containers every 15 seconds. |
| A service is not in **Drilldown → Logs** | The service wrote no lines in the time range. Set a longer range at the top right. Loki keeps lines for 7 days. `migrate` is usually not in the list: read its lines with `docker compose logs migrate`. |
| Some minutes of logs are missing | Alloy keeps retrying while Loki is down and catches up from Docker's copy when Loki is back. If lines are still missing, read them with `docker compose logs <service>`. |
| One very long line is missing | Lines over 256 KB are dropped. `docker compose logs alloy` shows `max entry size` or `line too big` for them. |
| The Overview shows `No data` | Run `docker compose ps container-status`. Its STATUS must show `(healthy)`. If not, read `docker compose logs container-status`. |
| `container-status` logs `cannot read the Docker API` with `HTTP 403` | `docker-api` refused the call. Recreate both services: `docker compose up -d --force-recreate docker-api container-status`. |
| A service shows `failed` | Open **Container events** on the Overview. The line shows the exit code. Then read the last lines of the service in **BioParser logs**. |
| The Traefik dashboard is empty | Traefik is not on. Add `:docker-compose.traefik.yml` to `COMPOSE_FILE` in `.env`, see [docker-compose.md](docker-compose.md). |
| Port 3000 is already in use | Set `GRAFANA_PORT=3001` in `.env`, then run `docker compose up -d grafana`. |
| Grafana warns `Skipping migration: Already executed, but not recorded in migration log` | Nothing to do. Grafana prints this once, on its first start with a new `grafana-data` volume, then records it and does not show it again. On OpenShift, Grafana prints it at each start, because each start has a new database. |
| `docker compose logs` mixes JSON and text lines | That is normal. BioParser writes JSON, and the other services keep their own formats. Read the logs in Grafana, where you can pick one service. In the terminal, follow one service, for example `docker compose logs -f mineru`, or hide the health checks: `docker compose logs -f \| grep -v /health`. |

## Rules

- **Never log secrets.** Passwords, tokens and API keys must not reach a log line. Everything a container prints is kept for 7 days, and everyone with the Grafana login can read it.
- **Treat logs as personal data.** They can hold IP addresses. Do not copy them outside the team.
- **Keep Loki closed.** Loki has no login. Do not publish its port, and do not add other services to the `logs` network.
- **Keep the Docker socket in `docker-api` only.** Do not mount it into another container. Add a service to the `docker-api` network only with a `socket-proxy.allow.*` label that allows only the calls it needs, as `container-status` has. Do not widen the `-allow...` rules or a label without a review.
