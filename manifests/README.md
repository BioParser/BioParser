# OKD/Kubernetes manifests

Note: The manifests were tested on a cluster with 100Gi of storage, 18 vCPUs and 70Gi of memory.

This folder includes the OKD/Kubernetes manifests (configs) for running BioParser on an OKD cluster. Docker compose can, and should be used instead, when running BioParser locally. See the project's main [README](../README.md) for more information about running BioParser using Docker Compose.

## Apply and diff

Use [okd-apply.sh](okd-apply.sh) from the repository root for the course cluster. The script defaults to namespace `biogpt-ohtu-s2026`. It runs `oc diff` and `oc apply` on the committed manifests in a fixed order, checks that Secret `bioparser-secret` exists, and restarts Deployment `vllm-server` when the CPU patch ConfigMap changes unless the `vllm-server` pod template changed in the same apply (new pods already mount the patch). If apply updates the patch ConfigMap but fails on a later manifest, the script still restarts `vllm-server` when needed so running pods do not keep the old patch code. Set `OKD_NAMESPACE` when you use a different project.

```sh
./manifests/okd-apply.sh validate
./manifests/okd-apply.sh diff
./manifests/okd-apply.sh apply --wait
./manifests/okd-apply.sh list
```

- `validate` runs local manifest checks without contacting the cluster.
- `list` prints which manifest files would be used (whole set by default, or one `--only` phase).
- `diff` runs `oc diff` on the same paths as `apply`. A non-zero exit code means the cluster differs.
- `apply` runs `oc apply` on those paths. The `logging` and `traefik` phases also make ConfigMaps from repository files: see [Logs](#logs-loki-alloy-and-grafana) and [HTTPS entry](#https-entry-traefik). It does not create or rotate secrets. See `okd-apply.sh --help` for `--only` phases. A run that includes [api-route.yaml](api/api-route.yaml) aborts unless `spec.host` matches `EXPECTED_ROUTE_HOST` in [okd-apply.sh](okd-apply.sh).

```sh
./manifests/okd-apply.sh apply --only config
```

Plain `oc apply -f manifests/` does not read subfolders such as `api/` or `vllm/`. Use `okd-apply.sh` or pass explicit paths.

vLLM on CPU requires the patch ConfigMap and startup verification. See [vllm/README.md](vllm/README.md).

## Configs and secrets

### Configs (ConfigMap)

[bioparser-configmap.yaml](bioparser-configmap.yaml) is the ConfigMap `bioparser-config`. Apply it with:

```sh
./manifests/okd-apply.sh apply --only config
```

Changing `bioparser-config` updates the API object in the cluster but does not restart pods. Deployments that use `envFrom` only read those values at container start. After `apply --only config`, restart `bioparser-api-dep`, `parser-worker`, `extractor-worker`, and `mineru` when keys they consume changed (for example vLLM timeouts or queue limits). vLLM itself does not use this ConfigMap.

No manifest sets a namespace in its YAML: pass `-n <project>` to [okd-apply.sh](okd-apply.sh) or `oc apply -n <project> -f …` when you fork the course setup. `tests/test_manifest_namespace.py` fails when a manifest sets a namespace.

The ConfigMap holds no secret. `BIOPARSER_REDIS_URL` and `BIOPARSER_DATABASE_URL` hold no password: each container reads its passwords from files. `tests/test_manifest_secrets.py` checks this file.

Because the OKD `vllm-server` manifest runs vLLM on CPU (`--max-num-seqs 1`), the committed ConfigMap sets `BIOPARSER_EXTRACT_SAMPLES: "0"` and `BIOPARSER_EXTRACT_MAX_CONCURRENCY: "1"` so the default extraction path uses its single-pass greedy fast path. If you point `BIOPARSER_VLLM_BASE_URL` at a GPU vLLM server (`--max-num-seqs 8`, `--max-model-len 32768`), set `BIOPARSER_EXTRACT_SAMPLES: "8"`, `BIOPARSER_EXTRACT_MIN_VOTES: "5"`, and `BIOPARSER_EXTRACT_MAX_CONCURRENCY: "4"` for full consensus voting.

### Secrets (Secret)

All secrets are in the Secret `bioparser-secret`. The containers read them from files. No secret is in an environment variable, a command line, the ConfigMap or Git. Each container mounts only the keys that it uses:

| Deployment | Container | Key in `bioparser-secret` | File |
|---|---|---|---|
| `bioparser-api-dep` | `migrate` (init container) | `POSTGRES_PASSWORD` | `/run/secrets/bioparser_database_password` |
| `bioparser-api-dep` | `migrate` (init container) | `POSTGRES_APP_PASSWORD` | `/run/secrets/postgres_app_password` |
| `bioparser-api-dep` | `bioparser-api` | `REDIS_PASSWORD` | `/run/secrets/bioparser_redis_password` |
| `bioparser-api-dep` | `bioparser-api` | `POSTGRES_APP_PASSWORD` | `/run/secrets/bioparser_database_password` |
| `bioparser-api-dep` | `bioparser-api` | `BIOPARSER_API_KEY` | `/run/secrets/bioparser_api_key` |
| `parser-worker`, `extractor-worker` | the worker | `REDIS_PASSWORD` | `/run/secrets/bioparser_redis_password` |
| `parser-worker`, `extractor-worker` | the worker | `POSTGRES_APP_PASSWORD` | `/run/secrets/bioparser_database_password` |
| `redis` | `redis` | `REDIS_PASSWORD` | `/etc/bioparser/secrets/redis_password` |
| `postgres` | `postgres` | `POSTGRES_PASSWORD` | `/etc/bioparser/secrets/postgres_password` |
| `vllm-server` | `vllm` | `HF_TOKEN` | `/etc/bioparser/secrets/hf_token` |
| `grafana` | `grafana` | `GRAFANA_ADMIN_PASSWORD` | `/etc/bioparser/secrets/grafana_admin_password` |

No volume is mounted at `/run/secrets` itself. On OKD, CRI-O mounts the subscription files of the node at `/run/secrets` in each container (`/usr/share/containers/mounts.conf`), and it drops a pod volume at that path. Our images read the files in `/run/secrets` (`secrets_dir`). For this reason, each of their files has its own mount (`subPath`), and `ls /run/secrets` also shows files of the node, for example `redhat.repo`. The images of Redis, Postgres, vLLM and Grafana read a path: their directory is `/etc/bioparser/secrets`.

`POSTGRES_PASSWORD` is the password of the superuser `bioparser`. Only Postgres and the `migrate` init container receive it. The API and the workers receive files from users, and they connect as `bioparser_app` with `POSTGRES_APP_PASSWORD` (#286). At each start, `migrate` gives `bioparser_app` the password in `POSTGRES_APP_PASSWORD`.

Each file has mode `0440`: only the owner (root) and the group of the file can read it. On OKD, the SCC `restricted-v2` gives each pod an `fsGroup`. Kubernetes gives the files that group, and the container user is in that group. On a cluster without an `fsGroup`, a container that does not run as root cannot read the files. Only `alloy` and `container-status` mount the token of the Kubernetes API: `alloy`'s Role lets it read only the pods of the namespace and their logs, and `container-status`'s Role lets it only list the pods of the namespace.

#### Make the Secret

Do these steps in the root directory of the repository. The script writes to the directory in `BIOPARSER_SECRETS_DIR` (from the shell, else from `.env`), else to `./secrets`. The local Compose stack reads the same directory. For the cluster, use a different directory outside the checkout. Then the cluster does not use the passwords of your local stack, and Git and the image build do not see the files.

The commands below give `BIOPARSER_SECRETS_DIR` only to the script, and they do not export it. For this reason, the local Compose stack keeps its own directory. In a new shell, set `OKD_SECRETS_DIR` again.

1. Set the directory of the cluster files. Then make a random value for each password and for the API key.
   ```sh
   OKD_SECRETS_DIR="$HOME/bioparser-okd-secrets"
   BIOPARSER_SECRETS_DIR="$OKD_SECRETS_DIR" python3 scripts/generate_secrets.py
   ```
2. Write your Hugging Face **read** token to `$OKD_SECRETS_DIR/hf_token`. The OKD vLLM manifest serves `bioparser/bioparser-qwen3.5-4b-b4v6`, a private Hugging Face repository that requires a read token with access to it; if the file is empty, vLLM downloads without authentication (public models only).
3. Make the Secret. The command line holds the file names, not the values.
   ```sh
   oc create secret generic bioparser-secret \
     --from-file=REDIS_PASSWORD="$OKD_SECRETS_DIR/redis_password" \
     --from-file=POSTGRES_PASSWORD="$OKD_SECRETS_DIR/postgres_password" \
     --from-file=POSTGRES_APP_PASSWORD="$OKD_SECRETS_DIR/postgres_app_password" \
     --from-file=BIOPARSER_API_KEY="$OKD_SECRETS_DIR/bioparser_api_key" \
     --from-file=HF_TOKEN="$OKD_SECRETS_DIR/hf_token" \
     --from-file=GRAFANA_ADMIN_PASSWORD="$OKD_SECRETS_DIR/grafana_admin_password"
   ```
   To add a key to a Secret that exists, use `oc set data`, for example `oc set data secret/bioparser-secret --from-file=GRAFANA_ADMIN_PASSWORD="$OKD_SECRETS_DIR/grafana_admin_password"`.

The script writes 64 hex digits. Your own Redis password must be printable ASCII without spaces, double quotes or backslashes. If it has other characters, Redis does not start, and the log of the pod shows the cause.

Change the Secret only with `oc create secret` and `oc set data`, not with `oc apply`. `oc apply` keeps a copy of all values in the annotation `kubectl.kubernetes.io/last-applied-configuration`.

Before you apply a changed manifest, look at the change on the cluster. `oc diff` shows the change, and it changes nothing. The SCC examines pods, not Deployments. Run `oc policy scc-subject-review` as a project admin of the namespace: it shows the SCC that accepts the pod of a Deployment, and it must show `restricted-v2`. With other identities, the result is different: a cluster-admin sees `anyuid`, and an `edit` user receives an error.

```sh
./manifests/okd-apply.sh diff --only app
oc policy scc-subject-review -f manifests/api/api-deployment.yaml
```

#### Rotate a secret

The containers read the files only at start. Kubernetes changes the files in `/etc/bioparser/secrets` of a pod that runs after some time, but a file with its own mount (`subPath`) does not change. To rotate a key, make a new file, put the file in the Secret, and restart the Deployments of the key:

| Key | Restart |
|---|---|
| `REDIS_PASSWORD` | `redis`, `bioparser-api-dep`, `parser-worker` and `extractor-worker` together. The clients cannot connect until all of them use the new file. |
| `POSTGRES_APP_PASSWORD` | `bioparser-api-dep` first: its `migrate` init container sets the new password. Then `parser-worker` and `extractor-worker`. |
| `BIOPARSER_API_KEY` | `bioparser-api-dep`. Give the new key to the clients of the API. |
| `HF_TOKEN` | `vllm-server`. |
| `GRAFANA_ADMIN_PASSWORD` | `grafana`. Each new pod starts with a new database and reads the password from the file. |
| `POSTGRES_PASSWORD` | Postgres keeps this password in its data. Do the steps below. |

For example, for `REDIS_PASSWORD`:

```sh
OKD_SECRETS_DIR="$HOME/bioparser-okd-secrets"
rm "$OKD_SECRETS_DIR/redis_password"
BIOPARSER_SECRETS_DIR="$OKD_SECRETS_DIR" python3 scripts/generate_secrets.py
oc set data secret/bioparser-secret --from-file=REDIS_PASSWORD="$OKD_SECRETS_DIR/redis_password"
oc rollout restart deployment/redis deployment/bioparser-api-dep deployment/parser-worker deployment/extractor-worker
```

For `POSTGRES_PASSWORD`, set the new password in Postgres. These steps do not restart Postgres:

1. The loop waits until the Postgres pod has the new file. The loop compares the two files, and it shows no value. Each try before the change prints `command terminated with exit code 1`: this message is not an error. On a test cluster, the loop waited 20 to 60 seconds.
2. `psql` reads the password from that file, not from a command line. The statement does not go to the log of Postgres.
3. `psql` ends the other sessions of the superuser. A session that the old password opened stays open after a change of the password.

```sh
OKD_SECRETS_DIR="$HOME/bioparser-okd-secrets"
rm "$OKD_SECRETS_DIR/postgres_password"
BIOPARSER_SECRETS_DIR="$OKD_SECRETS_DIR" python3 scripts/generate_secrets.py
oc set data secret/bioparser-secret --from-file=POSTGRES_PASSWORD="$OKD_SECRETS_DIR/postgres_password"
until oc exec -i deployment/postgres -- sh -c 'test "$(cat /etc/bioparser/secrets/postgres_password)" = "$(cat)"' < "$OKD_SECRETS_DIR/postgres_password"; do sleep 10; done
oc exec -i deployment/postgres -- psql -U bioparser -d bioparser -v ON_ERROR_STOP=1 <<'SQL'
SET log_statement = 'none';
SET log_min_error_statement = 'panic';
\set password `cat /etc/bioparser/secrets/postgres_password`
ALTER ROLE bioparser PASSWORD :'password';
SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = 'bioparser' AND pid <> pg_backend_pid();
SQL
oc rollout restart deployment/bioparser-api-dep
```

Then test the new password through the Service. In this image, Postgres accepts a connection through the local socket or `127.0.0.1` without a password (`trust`). A test through these connections does not prove the new password. The command below gives the password to `psql` from stdin. The output must be `1`:

```sh
oc exec -i deployment/postgres -- sh -c 'PGPASSWORD="$(cat)" psql -h postgres -U bioparser -d bioparser -tAc "SELECT 1"' < "$OKD_SECRETS_DIR/postgres_password"
```

After a leak of `POSTGRES_APP_PASSWORD`, end the sessions of `bioparser_app` after the restarts of the table. The API and the workers connect again with the new password:

```sh
oc exec deployment/postgres -- psql -U bioparser -d bioparser -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = 'bioparser_app'"
```

#### Test the cluster

These commands show no secret value. Redis must reply `NOAUTH Authentication required.`:

```sh
oc exec deployment/redis -- redis-cli ping
```

The API and the workers must connect as `bioparser_app`. The row `bioparser` must show count 1. This one session is the `psql` of the command below.

```sh
oc exec deployment/postgres -- psql -U bioparser -d bioparser -c "select usename, count(*) from pg_stat_activity where backend_type = 'client backend' group by usename"
```

The workers and the API must use the Redis password. `/ready` checks the API's Redis connection with an authenticated `PING`, which does not verify the workers. A client without the correct password cannot keep a connection: its first command fails, and `redis-py` closes the connection. The workers keep their connections open. The IP of each worker pod must be in the first list:

```sh
oc exec deployment/redis -- sh -c 'REDISCLI_AUTH="$(cat /etc/bioparser/secrets/redis_password)" redis-cli client list' | grep -o ' addr=[0-9.]*' | sort -u
oc get pods -l 'app in (parser-worker,extractor-worker)' -o custom-columns='POD:.metadata.name,IP:.status.podIP'
```

The API opens a Redis connection only when it sends a job. The command below makes the API connect with its own settings, and it shows no secret. The output must be `True`:

```sh
oc exec deployment/bioparser-api-dep -c bioparser-api -- python -c 'import redis; from bioparser.api.config import get_api_settings; s = get_api_settings(); p = s.redis_password; print(redis.Redis.from_url(str(s.redis_url), password=p.get_secret_value() if p else None).ping())'
```

Each container, except the init container `migrate`, must show its files from the table above, with mode `-r--r-----`. If your cluster does not run vLLM, do not use its command. In `/run/secrets`, the other entries come from the node, for example `redhat.repo`. `-L` shows the files, not the links of the kubelet:

```sh
oc exec deployment/bioparser-api-dep -c bioparser-api -- ls -lL /run/secrets
oc exec deployment/parser-worker -c parser-worker -- ls -lL /run/secrets
oc exec deployment/extractor-worker -c extractor-worker -- ls -lL /run/secrets
oc exec deployment/redis -- ls -lL /etc/bioparser/secrets
oc exec deployment/postgres -- ls -lL /etc/bioparser/secrets
oc exec deployment/vllm-server -- ls -lL /etc/bioparser/secrets
```

Through the Route, `/ready` must give 200 without a key. `/api/documents` must give 401 without the API key and 200 with the key. `curl` reads the key from a header file in the directory of the cluster files, not from a command line. On a cluster with a self-signed certificate, give `curl` the certificate with `--cacert`:

```sh
OKD_SECRETS_DIR="$HOME/bioparser-okd-secrets"
HOST="$(oc get route bioparser-route -o jsonpath='{.spec.host}')"
curl -s -o /dev/null -w '%{http_code}\n' "https://$HOST/ready"
curl -s -o /dev/null -w '%{http_code}\n' "https://$HOST/api/documents"
printf 'X-API-Key: %s\n' "$(cat "$OKD_SECRETS_DIR/bioparser_api_key")" > "$OKD_SECRETS_DIR/api_key_header"
curl -s -o /dev/null -w '%{http_code}\n' -H @"$OKD_SECRETS_DIR/api_key_header" "https://$HOST/api/documents"
rm "$OKD_SECRETS_DIR/api_key_header"
```

Each pod must show the SCC `restricted-v2`:

```sh
oc get pods -o custom-columns='POD:.metadata.name,SCC:.metadata.annotations.openshift\.io/scc'
```

## Logs: Loki, Alloy and Grafana

[logging/](logging/) runs the logging service of `docker-compose.logging.yml` on OKD. Loki keeps the lines for 7 days (`LOKI_RETENTION_PERIOD`). Alloy reads the output of each container through the Kubernetes API, not the Docker API, and sends it to Loki. The lines get the labels of Compose (`service_name` and `container`), so the dashboards in `docker/grafana/provisioning/dashboards/` work on OKD too. `bioparser-api` logs as `bioparser` and `mineru-cpu` as `mineru`. The init containers log under their own names, for example `wait-for-api`. `container-status` lists the pods through the Kubernetes API and logs their state for the panels of **BioParser overview**, as it does with the Docker API in Compose (see [docs/logs-quick-guide.md](../docs/logs-quick-guide.md)). The phase makes its ConfigMap `container-status-script` from `docker/container-status/container_status.py`. After a change of the script, run `oc rollout restart deployment/container-status`.

Before the first apply:

- An admin of the project makes the ServiceAccounts, the Roles and the RoleBindings of Alloy and `container-status` once. A user with the role `edit` can neither make nor read a Role or a RoleBinding. For this reason, the other phases leave them out. `container-status` can only list the pods of the namespace:
  ```sh
  ./manifests/okd-apply.sh apply --only rbac
  ```
  A namespace that ran the logging phase before `container-status` came: an admin runs this again before the next apply. Without the ServiceAccount `container-status`, its Deployment gets no pod, and `apply --wait` waits until its time limit.
- Add the key `GRAFANA_ADMIN_PASSWORD` to `bioparser-secret` (see [Make the Secret](#make-the-secret)).
- Grafana downloads the plugin Logs Drilldown from grafana.com before its first start (`GF_PLUGINS_PREINSTALL_SYNC`, needed by `docker/grafana/provisioning/plugins/`). The PVC `grafana-plugins` keeps the plugin across restarts.
- The phase makes three PVCs: `loki-data` (5 GiB), `alloy-data` (1 GiB) and `grafana-plugins` (256 MiB).

```sh
./manifests/okd-apply.sh apply --only logging --wait
```

The phase makes the ConfigMaps `loki-config` (from `docker/loki/loki.yaml`), `alloy-config` (from [logging/config.alloy](logging/config.alloy)), `container-status-script` (from `docker/container-status/container_status.py`), `grafana-datasources`, `grafana-dashboards` and `grafana-plugins-config` (from `docker/grafana/provisioning/`) and applies them server-side. For a new dashboard, add its JSON file to that folder. No manifest changes: Grafana shows the dashboard approximately 2 minutes after the apply. Loki, Alloy, `container-status`, the data source and the plugin settings read their config only at start. After a change, restart the Deployment, for example `oc rollout restart deployment/alloy`.

Grafana keeps its SQLite database in an `emptyDir`, not on a PVC. SQLite on NFS, for example on the storage class `cs-nfs` of the course cluster, stops Grafana with `disk I/O error`. The ConfigMaps and the Secret give each new pod the data sources, the dashboards and the admin password. Kubernetes deletes the `emptyDir` with the pod, and with it the changes in the Grafana UI, for example a user or a dashboard that you save in the UI. Add a dashboard as a JSON file in `docker/grafana/provisioning/dashboards/`. To change the admin password, change the Secret, then run `oc rollout restart deployment/grafana`.

Grafana has no Service and no Route, as in Compose, where it listens on `127.0.0.1` only. The people who can open it can already read the logs with `oc logs`. Open it through the Kubernetes API, and log in as `admin` with the password in `$OKD_SECRETS_DIR/grafana_admin_password`:

```sh
oc port-forward deployment/grafana 3000:3000
```

Then go to http://localhost:3000. To see that Loki gets the lines of each service, ask Loki for the values of `service_name` from the Grafana pod. The list must show `bioparser`, the workers, `mineru`, `vllm`, `postgres` and `redis`:

```sh
oc exec deployment/grafana -- curl -s http://loki:3100/loki/api/v1/label/service_name/values
```

## HTTPS entry: Traefik

The Route `bioparser-route` sends the requests to [Traefik](traefik/), as `docker-compose.traefik.yml` does in Compose. Traefik limits the requests of each client address, then sends them to Service `bioparser`. In Compose, Traefik also asks for a Basic Auth login. On OKD it does not: the API key is the only login. The API refuses each request without the key, except to its public paths (`PUBLIC_PATHS` in `src/bioparser/api/auth.py`): `/health`, `/ready`, `/docs`, `/docs/oauth2-redirect`, `/redoc`, `/openapi.json`, `/ui` and each path under `/ui/`. These paths are open to each client that can reach the Route. The rate limit also limits the keys that a client can try. The router ends TLS and replaces `X-Forwarded-For` with the address of the client (annotation `haproxy.router.openshift.io/set-forwarded-headers: replace`). Traefik reads the client address from that header, because each connection comes from the router. Traefik accepts the header only from private addresses (`trustedIPs` in [traefik/traefik.yml](traefik/traefik.yml)). Traefik deletes each request header with a character other than a letter, a digit or a dash in its name, for example `X_Api_Key` (`aliasHeadersStrategy`). Some servers read such a name as the name with dashes. Traefik also answers 400 to a path with an encoded `/`, `\`, `;`, `%`, `?`, `#` or null character, for example `%2F` (`encodedCharacters`). Uvicorn decodes them, and then Traefik and the API read a different path.

A full `apply` starts Traefik and waits until it is ready, then it changes the Route: before that, the router answers 503. `apply --only route` stops when Traefik has no ready pod. To do the two steps one at a time:

```sh
./manifests/okd-apply.sh apply --only traefik --wait
./manifests/okd-apply.sh apply --only route
```

The phase makes the ConfigMap `traefik-config` from [traefik/traefik.yml](traefik/traefik.yml) and [traefik/bioparser.yml](traefik/bioparser.yml). Traefik reads them only at start. After a change, run `oc rollout restart deployment/traefik`.

To test the API without Traefik, connect to its Service through the Kubernetes API. No Route goes to Service `bioparser`, because Traefik does not limit the requests of a Route there:

```sh
oc port-forward service/bioparser 8080:8080
```

Then go to http://localhost:8080/ready.

## Network policies

The policies in [networkpolicies/](networkpolicies/) let each pod accept only the connections of this table. Then a pod of another project, or a pod that an attacker controls, cannot connect to Postgres, Redis, MinerU or vLLM. vLLM and MinerU have no authentication, and MinerU parses the PDF files of the users.

| Server (port) | Policy | Clients |
|---|---|---|
| Traefik (8080) | `allow-traefik` | the OpenShift router |
| API `bioparser` (8080) | `allow-bioparser-api` | Traefik, and the `wait-for-api` init containers of both workers |
| Postgres (5432) | `allow-postgres` | the API pod (`wait-for-postgres`, `migrate`, `bioparser-api`) and both workers |
| Redis (6379) | `allow-redis` | the API and both workers |
| MinerU (8000) | `allow-mineru` | `parser-worker` |
| vLLM (8000) | `allow-vllm` | `extractor-worker` |
| Loki (3100) | `allow-loki` | Alloy and Grafana |

`deny-all-ingress` and `deny-all-egress` select each pod and allow nothing. Each `allow-<server>` policy names the server pods, their port and the client pods, and each `allow-egress-<client>` policy allows only the outbound traffic that workload needs (DNS on `openshift-dns`, internal service peers, kube-apiserver for `alloy` and `container-status`, and public HTTPS 443 for `vllm-server` and `grafana`). OpenShift adds the policies together: a pod accepts or initiates a connection when one policy allows it. The kubelet probes, `oc exec`, `oc rsh` and `oc port-forward` work with the policies.

Apply the policies only after the Route goes to Traefik, because `allow-bioparser-api` does not accept the router. Apply the allow policies first, then the deny policies. In the other order, the pods accept or make no connection until the allow policies are on the cluster. The phase `netpol` applies them in this order, and a full `apply` applies it after the Route. When the Route is on the cluster, `apply --only netpol` stops if the Route goes to another Service or Traefik has no ready pod. Without a Route, it applies the policies:

```sh
./manifests/okd-apply.sh apply --only netpol
```

To remove the policies, delete the deny policies first, then the allow policies:

```sh
oc delete networkpolicy deny-all-ingress deny-all-egress
oc delete networkpolicy -l app.kubernetes.io/part-of=bioparser
```

`oc get networkpolicy` must show only these 17 policies (2 deny, 7 ingress allow and 8 egress allow). A project template can add more policies, and OpenShift adds their connections to the connections of the table. The default template of OKD adds no policy. The template of the course cluster adds four policies:

| Policy | Connections that it allows | What to do |
|---|---|---|
| `allow-same-namespace` | From each pod of the namespace to each pod. Then the allow policies have no effect. | Delete it. |
| `allow-from-openshift-ingress` | From the router to each pod. Then a Route to Service `bioparser` skips Traefik, and `allow-traefik` has no effect. | Delete it. |
| `allow-from-openshift-monitoring` | From the monitoring of the cluster to each pod. | Keep it. |
| `deny-by-default` | None, as `deny-all-ingress`. | Keep it. |

Keep a copy of a template policy before you delete it. `oc create -f template-networkpolicies.yaml` puts the copy back:

```sh
oc get networkpolicy allow-same-namespace allow-from-openshift-ingress -o yaml > template-networkpolicies.yaml
oc delete networkpolicy allow-same-namespace allow-from-openshift-ingress
```

After `okd-apply.sh` applies the policies, it names the other policies of the namespace.

Give a new Service an allow policy and a row in `CONNECTIONS` in `tests/test_manifest_networkpolicies.py`, or the test fails. An allow policy for a port that is not in `CONNECTIONS` also fails the test. The policies select pods by their labels, so a user who can make pods in the project can also make a pod with the labels of a client.

`allow-traefik` selects the router by the namespace label `policy-group.network.openshift.io/ingress: ""`, and it has no `podSelector`. When the router uses the host network, the label is on the namespace `openshift-host-network`, and OVN-Kubernetes matches host traffic only for a peer without a `podSelector`.

To test the policies, run a pod without the labels of the table. Each line must show `blocked`. With `--labels=app=parser-worker`, only `postgres`, `redis`, `mineru` and `bioparser` must show `OPEN`. Do not give the test pod the label of a server: then its Service sends real requests to the test pod.

```sh
oc run np-probe --rm -i --restart=Never --image=docker.io/library/busybox:1.36 -- sh -c 'for t in postgres:5432 redis:6379 mineru:8000 vllm-server:8000 bioparser:8080 loki:3100 traefik:8080; do nc -z -w 3 ${t%:*} ${t#*:} && echo "OPEN $t" || echo "blocked $t"; done'
```

On a cluster with one node, for example CRC, each process of the node can connect to each pod, also without a policy. There, the Route works also without `allow-traefik`, so only a cluster with more nodes tests that policy.

## Other variables that need to be manually set/changed
If the public API hostname changes, edit `spec.host` in [api-route.yaml](api/api-route.yaml) and `EXPECTED_ROUTE_HOST` in [okd-apply.sh](okd-apply.sh) together. Until both match, `apply` and `diff` that include the Route will fail the host check.
