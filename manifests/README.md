# OKD/Kubernetes manifests

This folder includes the OKD/Kubernetes manifests (configs) for running BioParser on an OKD cluster. Docker compose can, and should be used instead, when running BioParser locally. See the project's main [README](../README.md) for more information about running BioParser using Docker Compose.

## Configs and secrets

### Configs (ConfigMap)

Copy [bioparser-configmap-example.yaml](bioparser-configmap-example.yaml) to `bioparser-configmap.yaml` in this folder. Git ignores the copy. Set `namespace` in the copy, then run:

```sh
oc apply -f manifests/bioparser-configmap.yaml
```

The ConfigMap holds no secret. `BIOPARSER_REDIS_URL` and `BIOPARSER_DATABASE_URL` hold no password: each container reads its passwords from files.

### Secrets (Secret)

All secrets are in the Secret `bioparser-secret`. The containers read them from files in `/run/secrets`. No secret is in an environment variable, a command line, the ConfigMap or Git. Each container mounts only the keys that it uses:

| Deployment | Container | Key in `bioparser-secret` | File in `/run/secrets` |
|---|---|---|---|
| `bioparser-api-dep` | `migrate` (init container) | `POSTGRES_PASSWORD` | `bioparser_database_password` |
| `bioparser-api-dep` | `migrate` (init container) | `POSTGRES_APP_PASSWORD` | `postgres_app_password` |
| `bioparser-api-dep` | `bioparser-api` | `REDIS_PASSWORD` | `bioparser_redis_password` |
| `bioparser-api-dep` | `bioparser-api` | `POSTGRES_APP_PASSWORD` | `bioparser_database_password` |
| `bioparser-api-dep` | `bioparser-api` | `BIOPARSER_API_KEY` | `bioparser_api_key` |
| `parser-worker`, `extractor-worker` | the worker | `REDIS_PASSWORD` | `bioparser_redis_password` |
| `parser-worker`, `extractor-worker` | the worker | `POSTGRES_APP_PASSWORD` | `bioparser_database_password` |
| `redis` | `redis` | `REDIS_PASSWORD` | `redis_password` |
| `postgres` | `postgres` | `POSTGRES_PASSWORD` | `postgres_password` |
| `vllm-server` | `vllm` | `HF_TOKEN` | `hf_token` |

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
2. Write your Hugging Face **read** token to `$OKD_SECRETS_DIR/hf_token`. If the file is empty, vLLM uses no token.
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

Before you apply a changed manifest, you can test it on the cluster. A server-side dry run uses the admission of the cluster, also the SCC, and it changes nothing:

```sh
oc apply --dry-run=server -f manifests/api/api-deployment.yaml
```

#### Rotate a secret

Kubernetes changes the files in a pod after some time, but the containers read the files only at start. To rotate a key, make a new file, put the file in the Secret, and restart the Deployments of the key:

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

For `POSTGRES_PASSWORD`, also set the new password in Postgres. After the restart, the Postgres pod has the new file. `psql` reads the password from that file, not from a command line:

```sh
OKD_SECRETS_DIR="$HOME/bioparser-okd-secrets"
rm "$OKD_SECRETS_DIR/postgres_password"
BIOPARSER_SECRETS_DIR="$OKD_SECRETS_DIR" python3 src/bioparser/scripts/generate_secrets.py
oc set data secret/bioparser-secret --from-file=POSTGRES_PASSWORD="$OKD_SECRETS_DIR/postgres_password"
oc rollout restart deployment/postgres
oc rollout status deployment/postgres
oc exec -i deployment/postgres -- psql -U bioparser -d bioparser -v ON_ERROR_STOP=1 <<'SQL'
\set password `cat /run/secrets/postgres_password`
ALTER ROLE bioparser PASSWORD :'password';
SQL
oc rollout restart deployment/bioparser-api-dep
```

#### A cluster with the old manifests

The old manifests gave the secrets to the containers as environment variables, and Redis had no password. The Secret held the two URLs with their passwords, and the API and the workers connected as the superuser. Do these steps in this order. The data in Postgres and Redis stays.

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
2. Make a password for Redis, and put it in the Secret. The script makes only the files that do not exist.
   ```sh
   BIOPARSER_SECRETS_DIR="$OKD_SECRETS_DIR" python3 src/bioparser/scripts/generate_secrets.py
   oc set data secret/bioparser-secret --from-file=REDIS_PASSWORD="$OKD_SECRETS_DIR/redis_password"
   ```
3. Copy `BIOPARSER_REDIS_URL` and `BIOPARSER_DATABASE_URL` from the example to your `bioparser-configmap.yaml`, without a password. Then run `oc apply -f manifests/bioparser-configmap.yaml`.
4. Apply the Deployments in this order. Redis comes last. The clients send the password first: `redis-py` sends it with `HELLO 3 AUTH`, and Redis without a password accepts each password. vLLM loads its model again, and this takes some minutes.
   ```sh
   oc apply -f manifests/postgres/postgres-deployment.yaml -f manifests/vllm/vllm-deployment.yaml -f manifests/mineru/mineru-deployment.yaml
   oc rollout status deployment/postgres
   oc apply -f manifests/api/api-deployment.yaml -f manifests/parser-worker/parser-worker-deployment.yaml -f manifests/extractor-worker/extractor-worker-deployment.yaml
   oc rollout status deployment/bioparser-api-dep
   oc rollout status deployment/parser-worker
   oc rollout status deployment/extractor-worker
   oc apply -f manifests/redis/redis-deployment.yaml
   ```
5. Remove the two URLs from the Secret, because they hold the passwords.
   ```sh
   oc set data secret/bioparser-secret BIOPARSER_REDIS_URL- BIOPARSER_DATABASE_URL-
   ```
6. The old manifests gave the superuser password to the API and the workers. Give the superuser a new password: do the steps for `POSTGRES_PASSWORD` in "Rotate a secret".

#### Test the cluster

These commands show no secret value. Redis must reply `NOAUTH Authentication required.`:

```sh
oc exec deployment/redis -- redis-cli ping
```

The API and the workers must connect as `bioparser_app`. At this time, only this `psql` connects as `bioparser`:

```sh
oc exec deployment/postgres -- psql -U bioparser -d bioparser -c "select usename, count(*) from pg_stat_activity where backend_type = 'client backend' group by usename"
```

Each container must show only its files from the table above:

```sh
oc exec deployment/bioparser-api-dep -c bioparser-api -- ls /run/secrets
```

## Other variables that need to be manually set/changed
In [api-route.yaml](/manifests/api/api-route.yaml), the following variables need to be updated:
- namespace
- host - host URL of the BioParser API
