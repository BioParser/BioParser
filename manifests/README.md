# OKD/Kubernetes manifests

This folder includes the OKD/Kubernetes manifests (configs) for running BioParser on an OKD cluster. Docker compose can, and should be used instead, when running BioParser locally. See the project's main [README](../README.md) for more information about running BioParser using Docker Compose.

## Configs and secrets

### Configs (ConfigMap)

[bioparser-configmap.yaml](bioparser-configmap.yaml) is the ConfigMap for the OKD project `biogpt-ohtu-s2026`. Apply it with:

```sh
oc apply -f manifests/bioparser-configmap.yaml
```

If you still have a local untracked `manifests/bioparser-configmap.yaml` from the old copy instructions, `git pull` may refuse with untracked working tree files would be overwritten. Compare your copy with this file in git, keep anything you still need elsewhere, delete the local file, then pull again.

For another cluster, copy this file, set `metadata.namespace`, and apply the copy. Other manifests have no namespace in yaml: apply them with `oc apply -n <project> -f …`.

The ConfigMap holds no secret. `BIOPARSER_REDIS_URL` and `BIOPARSER_DATABASE_URL` hold no password: each container reads its passwords from files. `tests/test_manifest_secrets.py` checks this file.

Because the OKD `vllm-server` manifest runs vLLM on CPU (`--max-num-seqs 1`), the committed ConfigMap sets `BIOPARSER_EXTRACT_SAMPLES: "0"` so the default extraction path uses its single-pass greedy fast path. If you point `BIOPARSER_VLLM_BASE_URL` at a GPU vLLM server (`--max-num-seqs 8`, `--max-model-len 32768`), set `BIOPARSER_EXTRACT_SAMPLES: "8"` and `BIOPARSER_EXTRACT_MIN_VOTES: "5"` for full consensus voting.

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

No volume is mounted at `/run/secrets` itself. On OKD, CRI-O mounts the subscription files of the node at `/run/secrets` in each container (`/usr/share/containers/mounts.conf`), and it drops a pod volume at that path. Our images read the files in `/run/secrets` (`secrets_dir`). For this reason, each of their files has its own mount (`subPath`), and `ls /run/secrets` also shows files of the node, for example `redhat.repo`. The images of Redis, Postgres and vLLM read a path: their directory is `/etc/bioparser/secrets`.

`POSTGRES_PASSWORD` is the password of the superuser `bioparser`. Only Postgres and the `migrate` init container receive it. The API and the workers receive files from users, and they connect as `bioparser_app` with `POSTGRES_APP_PASSWORD` (#286). At each start, `migrate` gives `bioparser_app` the password in `POSTGRES_APP_PASSWORD`.

Each file has mode `0440`: only the owner (root) and the group of the file can read it. On OKD, the SCC `restricted-v2` gives each pod an `fsGroup`. Kubernetes gives the files that group, and the container user is in that group. On a cluster without an `fsGroup`, a container that does not run as root cannot read the files. No pod mounts the token of the Kubernetes API, because no pod uses the API.

#### Make the Secret

Do these steps in the root directory of the repository. The script writes to the directory in `BIOPARSER_SECRETS_DIR` (from the shell, else from `.env`), else to `./secrets`. The local Compose stack reads the same directory. For the cluster, use a different directory outside the checkout. Then the cluster does not use the passwords of your local stack, and Git and the image build do not see the files.

The commands below give `BIOPARSER_SECRETS_DIR` only to the script, and they do not export it. For this reason, the local Compose stack keeps its own directory. In a new shell, set `OKD_SECRETS_DIR` again.

1. Set the directory of the cluster files. Then make a random value for each password and for the API key.
   ```sh
   OKD_SECRETS_DIR="$HOME/bioparser-okd-secrets"
   BIOPARSER_SECRETS_DIR="$OKD_SECRETS_DIR" python3 src/bioparser/scripts/generate_secrets.py
   ```
2. Write your Hugging Face **read** token to `$OKD_SECRETS_DIR/hf_token`. The default model `bioparser/bioparser-qwen3.5-4b-b4v6` is a private Hugging Face repository and requires a read token with access to it; if the file is empty, vLLM downloads without authentication (public models only).
3. Make the Secret. The command line holds the file names, not the values.
   ```sh
   oc create secret generic bioparser-secret \
     --from-file=REDIS_PASSWORD="$OKD_SECRETS_DIR/redis_password" \
     --from-file=POSTGRES_PASSWORD="$OKD_SECRETS_DIR/postgres_password" \
     --from-file=POSTGRES_APP_PASSWORD="$OKD_SECRETS_DIR/postgres_app_password" \
     --from-file=BIOPARSER_API_KEY="$OKD_SECRETS_DIR/bioparser_api_key" \
     --from-file=HF_TOKEN="$OKD_SECRETS_DIR/hf_token"
   ```

The script writes 64 hex digits. Your own Redis password must be printable ASCII without spaces, double quotes or backslashes. If it has other characters, Redis does not start, and the log of the pod shows the cause.

Change the Secret only with `oc create secret` and `oc set data`, not with `oc apply`. `oc apply` keeps a copy of all values in the annotation `kubectl.kubernetes.io/last-applied-configuration`.

Before you apply a changed manifest, look at the change on the cluster. `oc diff` shows the change, and it changes nothing. The SCC examines pods, not Deployments. Run `oc policy scc-subject-review` as a project admin of the namespace: it shows the SCC that accepts the pod of a Deployment, and it must show `restricted-v2`. With other identities, the result is different: a cluster-admin sees `anyuid`, and an `edit` user receives an error.

```sh
oc diff -f manifests/api/api-deployment.yaml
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
| `POSTGRES_PASSWORD` | Postgres keeps this password in its data. Do the steps below. |

For example, for `REDIS_PASSWORD`:

```sh
OKD_SECRETS_DIR="$HOME/bioparser-okd-secrets"
rm "$OKD_SECRETS_DIR/redis_password"
BIOPARSER_SECRETS_DIR="$OKD_SECRETS_DIR" python3 src/bioparser/scripts/generate_secrets.py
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
BIOPARSER_SECRETS_DIR="$OKD_SECRETS_DIR" python3 src/bioparser/scripts/generate_secrets.py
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

#### A cluster with the old manifests

The old manifests gave the secrets to the containers as environment variables, and Redis had no password. The Secret held the two URLs with their passwords, and the API and the workers connected as the superuser. The data in Postgres and Redis stays.

Do these steps in this order, when no job runs. Step 5 restarts Postgres, MinerU, vLLM, the API and both workers, and a job that runs at that time fails. If your cluster does not run a Deployment, for example vLLM or MinerU, remove its file from the commands in steps 4 and 5.

1. Write the values of the cluster to the directory of the cluster files. Then the directory and the Secret have the same values. `oc extract` writes one file for each key, and it shows no value.
   ```sh
   OKD_SECRETS_DIR="$HOME/bioparser-okd-secrets"
   mkdir -p -m 700 "$OKD_SECRETS_DIR"
   oc extract secret/bioparser-secret --to="$OKD_SECRETS_DIR" --keys=POSTGRES_PASSWORD,POSTGRES_APP_PASSWORD,BIOPARSER_API_KEY,HF_TOKEN
   mv "$OKD_SECRETS_DIR/POSTGRES_PASSWORD" "$OKD_SECRETS_DIR/postgres_password"
   mv "$OKD_SECRETS_DIR/POSTGRES_APP_PASSWORD" "$OKD_SECRETS_DIR/postgres_app_password"
   mv "$OKD_SECRETS_DIR/BIOPARSER_API_KEY" "$OKD_SECRETS_DIR/bioparser_api_key"
   mv "$OKD_SECRETS_DIR/HF_TOKEN" "$OKD_SECRETS_DIR/hf_token"
   ```
2. Make a password for Redis, and put it in the Secret. The script makes only the files that do not exist. The new value replaces the old value of the `REDIS_PASSWORD` key. No pod used the old value, because Redis had no password. The script also makes `grafana_admin_password`, which the cluster does not use.
   ```sh
   BIOPARSER_SECRETS_DIR="$OKD_SECRETS_DIR" python3 src/bioparser/scripts/generate_secrets.py
   oc set data secret/bioparser-secret --from-file=REDIS_PASSWORD="$OKD_SECRETS_DIR/redis_password"
   ```
3. Make sure `BIOPARSER_REDIS_URL` and `BIOPARSER_DATABASE_URL` in `manifests/bioparser-configmap.yaml` hold no password (as in git). Then run `oc apply -f manifests/bioparser-configmap.yaml`.
4. Look at the change of each Deployment. Each line that the command below shows must start with `-`. A line that starts with a space or `+` is an old `secretKeyRef` that stays. Then the Deployment has no `last-applied-configuration` annotation: use `oc replace -f` instead of `oc apply -f` for that file.
   ```sh
   oc diff -f manifests/postgres/postgres-deployment.yaml -f manifests/vllm/vllm-deployment.yaml -f manifests/mineru/mineru-deployment.yaml -f manifests/api/api-deployment.yaml -f manifests/parser-worker/parser-worker-deployment.yaml -f manifests/extractor-worker/extractor-worker-deployment.yaml | grep secretKeyRef
   ```
5. Apply each Deployment, but not Redis. The chain shows "all rollouts are complete" only when each command in it is successful. Each `oc rollout status` waits 10 minutes at most. If the chain stops with an error, stop and go back (see below). vLLM loads its model again, and this takes some minutes.
   ```sh
   oc apply -f manifests/postgres/postgres-deployment.yaml -f manifests/vllm/vllm-deployment.yaml -f manifests/mineru/mineru-deployment.yaml
   oc rollout status deployment/postgres --timeout=10m \
     && oc apply -f manifests/api/api-deployment.yaml -f manifests/parser-worker/parser-worker-deployment.yaml -f manifests/extractor-worker/extractor-worker-deployment.yaml \
     && oc rollout status deployment/bioparser-api-dep --timeout=10m \
     && oc rollout status deployment/parser-worker --timeout=10m \
     && oc rollout status deployment/extractor-worker --timeout=10m \
     && echo "all rollouts are complete"
   ```
6. Do this step only after the message "all rollouts are complete". If a rollout fails, stop and go back (see below). The clients already send the password. `redis-py` sends it with `HELLO 3 AUTH`, and Redis without a password accepts each password. While Redis restarts, the workers log `CRITICAL` errors, for example `Error 111 connecting to redis:6379`, for some seconds. Then they connect again.
   ```sh
   oc apply -f manifests/redis/redis-deployment.yaml
   oc rollout status deployment/redis --timeout=10m
   ```
7. Do the tests in "Test the cluster". If a test fails, go back.
8. Remove the old values. After this step, you cannot go back to the old manifests. The two URLs in the Secret hold the passwords. If the Secret came from `oc apply`, its annotation holds a copy of all old values. Your old local copy `manifests/bioparser-secret.yaml` holds them too.
   ```sh
   oc set data secret/bioparser-secret BIOPARSER_REDIS_URL- BIOPARSER_DATABASE_URL-
   oc annotate secret/bioparser-secret kubectl.kubernetes.io/last-applied-configuration-
   rm -f manifests/bioparser-secret.yaml
   ```
9. The old manifests gave the superuser password to the API and the workers, and the parser worker opens PDF files from users. Give the superuser a new password: do the steps for `POSTGRES_PASSWORD` in "Rotate a secret".
10. Look for roles and rights that you do not know. In the first command, only `bioparser` has `t` in the five columns. Each other role, for example `bioparser_app`, must have `f` in all five columns. The second command must show no row: `bioparser_app` must be a member of no role.
    ```sh
    oc exec deployment/postgres -- psql -U bioparser -d bioparser -c "SELECT rolname, rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls FROM pg_roles WHERE rolname NOT LIKE 'pg\_%'"
    oc exec deployment/postgres -- psql -U bioparser -d bioparser -c "SELECT r.rolname FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.roleid JOIN pg_roles a ON a.oid = m.member WHERE a.rolname = 'bioparser_app'"
    ```

**Go back.** Before step 8, you can go back to the old manifests. Undo only the Deployments that you applied. If you did step 6, undo Redis first: then Redis has no password again, and the old clients can connect.

```sh
oc rollout undo deployment/redis
oc rollout undo deployment/bioparser-api-dep
oc rollout undo deployment/parser-worker
oc rollout undo deployment/extractor-worker
oc rollout undo deployment/postgres
oc rollout undo deployment/vllm-server
oc rollout undo deployment/mineru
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

The workers and the API must use the Redis password. `/ready` opens only a TCP connection to Redis. This TCP connection does not prove that the clients use the password. A client without the correct password cannot keep a connection: its first command fails, and `redis-py` closes the connection. The workers keep their connections open. The IP of each worker pod must be in the first list:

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

Through the Route, `/ready` must give 200. `/api/documents` must give 401 without the key and 200 with the key. The key goes into a header file in the directory of the cluster files, not into a command line. On a cluster with a self-signed certificate, give `curl` the certificate with `--cacert`:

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

## Other variables that need to be manually set/changed
In [api-route.yaml](/manifests/api/api-route.yaml), update `spec.host` to the public URL of the BioParser API. Apply with `oc apply -n <project> -f manifests/api/api-route.yaml`.
