#!/usr/bin/env bash
# Apply or diff BioParser OKD manifests for the course cluster (biogpt-ohtu-s2026).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MANIFESTS="${ROOT}/manifests"
TMP_DIR="$(mktemp -d)"
cleanup_tmp_dir() {
  rm -rf "$TMP_DIR"
}
trap cleanup_tmp_dir EXIT
trap 'cleanup_tmp_dir; exit 130' INT
trap 'cleanup_tmp_dir; exit 143' TERM

# This repo's OKD manifests target one namespace and Route host. Override namespace with -n if needed.
DEFAULT_OKD_NAMESPACE="biogpt-ohtu-s2026"
EXPECTED_ROUTE_HOST="bioparser-biogpt-ohtu-s2026.ext.okd-cs-test-0.k8s.cs.helsinki.fi"
# The phases of the default apply, in order.
DEFAULT_PHASES=(config storage services core app redis logging traefik route netpol)
# A ConfigMap holds at most 1 MiB. Keep a margin for the keys and the metadata.
CONFIGMAP_MAX_BYTES=1000000

usage() {
  cat <<EOF
Usage: manifests/okd-apply.sh <command> [options]

Commands:
  validate   Local checks (no cluster). Fails if vLLM patch wiring is incomplete.
  list       Print manifest paths for a phase (one per line).
  diff       Run oc diff on the selected manifest set (exit 1 when cluster differs).
  apply      Run oc apply on the selected manifest set.

Options:
  -n NAMESPACE   OKD project (default: OKD_NAMESPACE, else ${DEFAULT_OKD_NAMESPACE})
  --only PHASE   config | storage | services | core | app | redis | logging | traefik | route |
                 netpol | vllm | rbac
                 (default: every manifest below; validate ignores --only)
  --wait         After apply, run oc rollout status for touched Deployments (10m timeout each)

Phases apply in this order (default apply uses the full list):
  1. config      bioparser-configmap.yaml, vllm CPU patch ConfigMap
  2. storage     PersistentVolumeClaims
  3. services    Services and ImageStreams
  4. core        postgres, all manifests/vllm/*.yaml, mineru Deployments
  5. app         API and worker Deployments
  6. redis       redis Deployment
  7. logging     Loki, Alloy, Grafana and container-status (manifests/logging/), and their
                 ConfigMaps
  8. traefik     Traefik (manifests/traefik/) and its ConfigMap
  9. route       api-route.yaml to Traefik (course host for ${DEFAULT_OKD_NAMESPACE})
 10. netpol      NetworkPolicies: the allow policies, then deny-all-ingress and deny-all-egress

Not in the default apply:
  rbac           The ServiceAccounts, Roles and RoleBindings of Alloy and container-status.
                 An admin of the project applies them once: the role edit can neither make
                 nor read a Role.

The logging and traefik phases make ConfigMaps from repository files (loki-config,
alloy-config, grafana-plugins-config, grafana-datasources, grafana-dashboards,
container-status-script and traefik-config) and apply them server-side.
list prints only manifest files.

Secrets are not applied by this script. See manifests/README.md.

Examples:
  ./manifests/okd-apply.sh validate
  ./manifests/okd-apply.sh diff
  ./manifests/okd-apply.sh apply --wait
  ./manifests/okd-apply.sh apply --only vllm --wait
EOF
}

die() {
  echo "error: $*" >&2
  exit 1
}

require_cmd() {
  command -v "$1" >/dev/null 2>&1 || die "missing command: $1"
}

resolve_namespace() {
  if [[ -n "${OPT_NAMESPACE:-}" ]]; then
    echo "$OPT_NAMESPACE"
    return
  fi
  if [[ -n "${OKD_NAMESPACE:-}" ]]; then
    echo "$OKD_NAMESPACE"
    return
  fi
  echo "$DEFAULT_OKD_NAMESPACE"
}

emit_required_files() {
  local path
  for path in "$@"; do
    if [[ ! -f "$path" ]]; then
      echo "error: missing manifest $path" >&2
      return 1
    fi
    printf '%s\n' "$path"
  done
}

gather_vllm_yamls() {
  local path found=0
  while IFS= read -r path; do
    found=1
    printf '%s\n' "$path"
  done < <(find "$MANIFESTS/vllm" -maxdepth 1 -name '*.yaml' -print 2>/dev/null | LC_ALL=C sort)
  if [[ "$found" -ne 1 ]]; then
    echo "error: no YAML under manifests/vllm" >&2
    return 1
  fi
}

# The allow policies come before deny-all-ingress. In the other order, the pods accept no
# connection until the allow policies are on the cluster.
gather_allow_policies() {
  local path found=0
  while IFS= read -r path; do
    found=1
    printf '%s\n' "$path"
  done < <(find "$MANIFESTS/networkpolicies" -maxdepth 1 -name 'allow-*.yaml' -print 2>/dev/null | LC_ALL=C sort)
  if [[ "$found" -ne 1 ]]; then
    echo "error: no allow-*.yaml under manifests/networkpolicies" >&2
    return 1
  fi
}

files_for_phase() {
  local phase="$1"
  case "$phase" in
    config)
      emit_required_files \
        "$MANIFESTS/bioparser-configmap.yaml" \
        "$MANIFESTS/vllm/vllm-cpu-patch-configmap.yaml"
      ;;
    storage)
      emit_required_files \
        "$MANIFESTS/artifact-persistentvolumeclaim.yaml" \
        "$MANIFESTS/postgres/postgres-data-persistentvolumeclaim.yaml" \
        "$MANIFESTS/redis/redis-data-persistentvolumeclaim.yaml" \
        "$MANIFESTS/vllm/vllm-persistentvolumeclaim.yaml"
      ;;
    services)
      emit_required_files \
        "$MANIFESTS/api/api-imagestream.yaml" \
        "$MANIFESTS/api/migrate-imagestream.yaml" \
        "$MANIFESTS/mineru/mineru-imagestream.yaml" \
        "$MANIFESTS/parser-worker/parser-worker-imagestream.yaml" \
        "$MANIFESTS/extractor-worker/extractor-worker-imagestream.yaml" \
        "$MANIFESTS/api/api-service.yaml" \
        "$MANIFESTS/postgres/postgres-service.yaml" \
        "$MANIFESTS/redis/redis-service.yaml" \
        "$MANIFESTS/mineru/mineru-service.yaml" \
        "$MANIFESTS/vllm/vllm-service.yaml"
      ;;
    vllm)
      gather_vllm_yamls
      ;;
    core)
      local core_tmp
      core_tmp="$(mktemp "$TMP_DIR/core.XXXXXX")"
      emit_required_files \
        "$MANIFESTS/postgres/postgres-deployment.yaml" \
        "$MANIFESTS/mineru/mineru-deployment.yaml" >"$core_tmp" \
        || { rm -f "$core_tmp"; return 1; }
      gather_vllm_yamls >>"$core_tmp" || { rm -f "$core_tmp"; return 1; }
      LC_ALL=C sort -u "$core_tmp"
      rm -f "$core_tmp"
      ;;
    app)
      emit_required_files \
        "$MANIFESTS/api/api-deployment.yaml" \
        "$MANIFESTS/parser-worker/parser-worker-deployment.yaml" \
        "$MANIFESTS/extractor-worker/extractor-worker-deployment.yaml"
      ;;
    redis)
      emit_required_files "$MANIFESTS/redis/redis-deployment.yaml"
      ;;
    logging)
      emit_required_files \
        "$MANIFESTS/logging/loki-data-persistentvolumeclaim.yaml" \
        "$MANIFESTS/logging/alloy-data-persistentvolumeclaim.yaml" \
        "$MANIFESTS/logging/grafana-plugins-persistentvolumeclaim.yaml" \
        "$MANIFESTS/logging/loki-service.yaml" \
        "$MANIFESTS/logging/loki-deployment.yaml" \
        "$MANIFESTS/logging/alloy-deployment.yaml" \
        "$MANIFESTS/logging/grafana-deployment.yaml" \
        "$MANIFESTS/logging/container-status-deployment.yaml"
      ;;
    traefik)
      emit_required_files \
        "$MANIFESTS/traefik/traefik-service.yaml" \
        "$MANIFESTS/traefik/traefik-deployment.yaml"
      ;;
    route)
      emit_required_files "$MANIFESTS/api/api-route.yaml"
      ;;
    netpol)
      gather_allow_policies
      emit_required_files \
        "$MANIFESTS/networkpolicies/deny-all-ingress.yaml" \
        "$MANIFESTS/networkpolicies/deny-all-egress.yaml"
      ;;
    rbac)
      emit_required_files \
        "$MANIFESTS/logging/alloy-rbac.yaml" \
        "$MANIFESTS/logging/container-status-rbac.yaml"
      ;;
    *)
      echo "error: unknown phase: $phase (use config|storage|services|core|app|redis|logging|traefik|route|netpol|vllm|rbac)" >&2
      return 1
      ;;
  esac
}

files_default() {
  local tmp combined phase
  tmp="$(mktemp "$TMP_DIR/default.XXXXXX")"
  combined="$(mktemp "$TMP_DIR/combined.XXXXXX")"
  for phase in "${DEFAULT_PHASES[@]}"; do
    files_for_phase "$phase" >>"$tmp" || { rm -f "$tmp" "$combined"; return 1; }
  done
  awk 'NF && !seen[$0]++' "$tmp" >"$combined"
  cat "$combined"
  rm -f "$tmp" "$combined"
}

collect_files() {
  local phase="${1:-}"
  local list_tmp
  list_tmp="$(mktemp "$TMP_DIR/list.XXXXXX")"
  FILES=()
  if [[ -z "$phase" ]]; then
    files_default >"$list_tmp" || { rm -f "$list_tmp"; die "failed to collect manifest list"; }
  else
    files_for_phase "$phase" >"$list_tmp" || { rm -f "$list_tmp"; die "failed to collect manifest list"; }
  fi
  while IFS= read -r line; do
    [[ -n "$line" ]] && FILES+=("$line")
  done <"$list_tmp"
  rm -f "$list_tmp"
  (( ${#FILES[@]} > 0 )) || die "no manifests selected"
}

# The ConfigMaps of a phase that this script makes from repository files, so that a new
# dashboard needs no manifest change. One line each, with tabs: the name, then the files or
# folders. A folder gives one key for each file in it.
generated_configmaps() {
  local phase="$1"
  case "$phase" in
    logging)
      printf '%s\t%s\n' \
        loki-config "$ROOT/docker/loki/loki.yaml" \
        alloy-config "$MANIFESTS/logging/config.alloy" \
        grafana-plugins-config "$ROOT/docker/grafana/provisioning/plugins" \
        grafana-datasources "$ROOT/docker/grafana/provisioning/datasources" \
        grafana-dashboards "$ROOT/docker/grafana/provisioning/dashboards" \
        container-status-script "$ROOT/docker/container-status/container_status.py"
      ;;
    traefik)
      printf '%s\t%s\t%s\n' \
        traefik-config "$MANIFESTS/traefik/traefik.yml" "$MANIFESTS/traefik/bioparser.yml"
      ;;
  esac
}

# The keys of bioparser-secret that a phase needs, besides the keys of the app.
secret_keys_for_phase() {
  case "$1" in
    logging) echo GRAFANA_ADMIN_PASSWORD ;;
  esac
}

# Without its key, a pod waits in ContainerCreating (FailedMount). The template prints
# "yes" for a key that exists, never its value.
check_secret_keys() {
  local ns="$1" phase key found
  local -a phases=("${DEFAULT_PHASES[@]}")
  [[ -z "$OPT_ONLY" ]] || phases=("$OPT_ONLY")
  for phase in "${phases[@]}"; do
    while IFS= read -r key; do
      [[ -n "$key" ]] || continue
      found="$(oc get secret bioparser-secret -n "$ns" \
        -o go-template="{{if index .data \"$key\"}}yes{{end}}")"
      [[ "$found" == yes ]] || die "bioparser-secret has no key $key (see manifests/README.md)"
    done < <(secret_keys_for_phase "$phase")
  done
}

collect_generated() {
  local phase="${1:-}" line
  local -a phases=("${DEFAULT_PHASES[@]}")
  [[ -z "$phase" ]] || phases=("$phase")
  GENERATED=()
  for phase in "${phases[@]}"; do
    while IFS= read -r line; do
      [[ -n "$line" ]] && GENERATED+=("$line")
    done < <(generated_configmaps "$phase")
  done
}

validate_generated_configmaps() {
  local line name source bytes total
  local -a parts
  while IFS= read -r line; do
    IFS=$'\t' read -r -a parts <<<"$line"
    name="${parts[0]}"
    total=0
    for source in "${parts[@]:1}"; do
      [[ -e "$source" ]] || die "missing source of configmap/$name: $source"
      bytes="$(find "$source" -maxdepth 1 -type f -exec cat {} + | wc -c)"
      total=$((total + bytes))
    done
    (( total < CONFIGMAP_MAX_BYTES )) \
      || die "configmap/$name would hold $total bytes; a ConfigMap holds at most 1 MiB"
  done < <(generated_configmaps logging; generated_configmaps traefik)
}

render_configmap() {
  local name="$1"
  shift
  local -a args=()
  local source
  for source in "$@"; do
    args+=("--from-file=$source")
  done
  oc create configmap "$name" "${args[@]}" --dry-run=client -o yaml
}

# Server-side apply: a client-side apply keeps a copy of the whole ConfigMap in an
# annotation, which holds at most 256 KiB.
run_generated() {
  local subcommand="$1" ns="$2" line code=0 rc
  local -a parts
  for line in "${GENERATED[@]}"; do
    IFS=$'\t' read -r -a parts <<<"$line"
    rc=0
    render_configmap "${parts[@]}" \
      | oc "$subcommand" --server-side --force-conflicts --field-manager=okd-apply -n "$ns" -f - \
      || rc=$?
    if [[ "$subcommand" == diff && "$rc" -eq 1 ]]; then
      code=1
    elif [[ "$rc" -ne 0 ]]; then
      return "$rc"
    fi
  done
  return "$code"
}

validate_vllm_patch() {
  local deploy="$MANIFESTS/vllm/vllm-deployment.yaml"
  local cm="$MANIFESTS/vllm/vllm-cpu-patch-configmap.yaml"
  [[ -f "$deploy" ]] || die "missing $deploy"
  [[ -f "$cm" ]] || die "missing $cm"

  grep -q 'mountPath: /etc/bioparser/vllm-cpu-patch' "$deploy" \
    || die "vllm-deployment.yaml must mount the CPU patch directory"
  grep -q 'name: vllm-cpu-patch' "$deploy" \
    || die "vllm-deployment.yaml must reference ConfigMap vllm-cpu-patch"
  grep -q 'verify-cpu-logprob-patch.py' "$deploy" \
    || die "vllm-deployment.yaml must run verify-cpu-logprob-patch.py before vllm serve"
  grep -q 'sitecustomize.py' "$cm" \
    || die "vllm-cpu-patch ConfigMap must include sitecustomize.py"
  grep -q 'verify-cpu-logprob-patch.py' "$cm" \
    || die "vllm-cpu-patch ConfigMap must include verify-cpu-logprob-patch.py"

  local vllm_list_tmp first_vllm
  vllm_list_tmp="$(mktemp "$TMP_DIR/vllm.XXXXXX")"
  gather_vllm_yamls >"$vllm_list_tmp" || { rm -f "$vllm_list_tmp"; die "no YAML under manifests/vllm"; }
  first_vllm="$(head -1 "$vllm_list_tmp")"
  rm -f "$vllm_list_tmp"
  [[ "$first_vllm" == "$MANIFESTS/vllm/vllm-cpu-patch-configmap.yaml" ]] \
    || die "vllm-cpu-patch-configmap.yaml must sort before vllm-deployment.yaml under manifests/vllm/"
}

cmd_validate() {
  validate_vllm_patch
  validate_generated_configmaps
  echo "ok: manifest sanity checks passed"
}

preflight_cluster() {
  local ns="$1"
  local server
  server="$(oc whoami --show-server 2>/dev/null || true)"
  if [[ -n "$server" ]]; then
    echo "cluster: $server (namespace=$ns)"
  else
    echo "cluster: $(oc config current-context) (namespace=$ns)"
  fi
  oc get secret bioparser-secret -n "$ns" >/dev/null \
    || die "secret bioparser-secret not found in $ns (create it first; see manifests/README.md)"
  check_secret_keys "$ns"
}

guard_route_phase() {
  local host
  host="$(awk '$1 == "host:" { gsub(/"/, "", $2); print $2; exit }' "$MANIFESTS/api/api-route.yaml")"
  [[ -n "$host" ]] || die "api-route.yaml has no spec.host"
  if [[ "$host" != "$EXPECTED_ROUTE_HOST" ]]; then
    die "api-route.yaml host is $host but okd-apply.sh expects $EXPECTED_ROUTE_HOST; edit both together (see manifests/README.md)"
  fi
  echo "route: will apply host=$host"
}

selection_includes_route() {
  local file
  for file in "$@"; do
    [[ "$file" == */api/api-route.yaml ]] && return 0
  done
  return 1
}

run_oc() {
  local subcommand="$1"
  shift
  local ns="$1"
  shift
  local -a files=("$@")
  (( ${#files[@]} > 0 )) || die "no manifest files selected for $subcommand"

  local -a oc_args=(-n "$ns")
  local file
  for file in "${files[@]}"; do
    oc_args+=(-f "$file")
  done

  if [[ "$subcommand" == diff ]]; then
    oc diff "${oc_args[@]}" || {
      local code=$?
      [[ "$code" -eq 1 ]] && exit 1
      exit "$code"
    }
    return
  fi

  if [[ "$subcommand" != apply ]]; then
    die "unknown oc subcommand: $subcommand"
  fi

  local out code=0
  out="$(oc apply "${oc_args[@]}" 2>&1)" || code=$?
  APPLY_OUTPUT="$out"
  if [[ "$code" -eq 0 ]]; then
    printf '%s\n' "$out"
  else
    printf '%s\n' "$out" >&2
  fi
  return "$code"
}

# The Route goes to Traefik. It changes only after Traefik is ready: before that, the
# router answers 503. The NetworkPolicies come after the Route: allow-bioparser-api does
# not accept the router.
split_route_files() {
  BEFORE_ROUTE=()
  ROUTE_FILES=()
  AFTER_ROUTE=()
  local file
  for file in "$@"; do
    case "$file" in
      */api/api-route.yaml) ROUTE_FILES+=("$file") ;;
      */networkpolicies/*) AFTER_ROUTE+=("$file") ;;
      *) BEFORE_ROUTE+=("$file") ;;
    esac
  done
}

# Without the route phase, the policies can come before the Route goes to Traefik. Then the
# router loses its connection to the API on a cluster with more nodes.
guard_route_goes_to_traefik() {
  local ns="$1" target
  # No Route gives no output. Another error stops the script: the guard does not fail open.
  target="$(oc get route bioparser-route -n "$ns" --ignore-not-found -o jsonpath='{.spec.to.name}')" \
    || die "cannot read Route bioparser-route in $ns"
  [[ -n "$target" ]] || return 0
  [[ "$target" == traefik ]] \
    || die "Route bioparser-route goes to Service $target, not traefik: apply --only traefik --wait and --only route first"
  wait_for_traefik "$ns"
}

# A policy that this script did not apply, for example from a project template, adds its
# connections to the connections of our policies. Only a note: a read error gives no note.
note_other_networkpolicies() {
  local ns="$1" others
  others="$(oc get networkpolicy -n "$ns" -l 'app.kubernetes.io/part-of!=bioparser' \
    -o jsonpath='{.items[*].metadata.name}' 2>/dev/null)" || return 0
  [[ -n "$others" ]] || return 0
  echo "note: NetworkPolicies that okd-apply.sh did not apply: $others"
  echo "note: OpenShift adds their connections to ours. See Network policies in manifests/README.md."
}

wait_for_traefik() {
  local ns="$1"
  shift
  local file ready
  for file in "$@"; do
    if [[ "$file" == */traefik/traefik-deployment.yaml ]]; then
      echo "waiting for deployment/traefik before the Route changes"
      oc rollout status -n "$ns" deployment/traefik --timeout=10m
      return
    fi
  done
  ready="$(oc get deployment traefik -n "$ns" -o jsonpath='{.status.readyReplicas}' 2>/dev/null || true)"
  [[ "${ready:-0}" -ge 1 ]] \
    || die "deployment/traefik has no ready pod: run apply --only traefik --wait before the Route"
}

deployments_in_files() {
  local file
  for file in "$@"; do
    awk '
      /^kind: Deployment$/ { want = 1; next }
      want && /^  name: / { print $2; want = 0 }
    ' "$file"
  done
}

cmd_apply_wait() {
  local ns="$1"
  shift
  local -a files=("$@")
  local dep
  while IFS= read -r dep; do
    [[ -n "$dep" ]] || continue
    echo "waiting for deployment/$dep"
    oc rollout status -n "$ns" "deployment/$dep" --timeout=10m
  done < <(deployments_in_files "${files[@]}" | LC_ALL=C sort -u)
}

vllm_template_hash() {
  local ns="$1"
  oc get deployment vllm-server -n "$ns" -o jsonpath='{.spec.template}' 2>/dev/null \
    | sha256sum \
    | awk '{print $1}'
}

files_include_vllm_deployment() {
  local file
  for file in "$@"; do
    [[ "$(basename "$file")" == "vllm-deployment.yaml" ]] && return 0
  done
  return 1
}

capture_vllm_template_before_apply() {
  local ns="$1"
  VLLM_TEMPLATE_BEFORE=""
  if ! oc get deployment vllm-server -n "$ns" >/dev/null 2>&1; then
    return
  fi
  VLLM_TEMPLATE_BEFORE="$(vllm_template_hash "$ns")"
}

maybe_restart_vllm_for_patch_configmap() {
  local ns="$1"
  local output="$2"
  shift 2
  local -a files=("$@")
  if ! grep -qE 'configmap/vllm-cpu-patch (configured|created)' <<<"$output"; then
    return
  fi
  if ! oc get deployment vllm-server -n "$ns" >/dev/null 2>&1; then
    echo "skip vllm restart: deployment/vllm-server not present yet"
    return
  fi
  if files_include_vllm_deployment "${files[@]}"; then
    local after
    after="$(vllm_template_hash "$ns")"
    if [[ -z "$VLLM_TEMPLATE_BEFORE" ]]; then
      echo "skip vllm restart: vllm-server deployment created in this apply"
      return
    fi
    if [[ "$VLLM_TEMPLATE_BEFORE" != "$after" ]]; then
      echo "skip vllm restart: vllm-server pod template changed in this apply"
      return
    fi
  fi
  echo "restarting deployment/vllm-server (patch ConfigMap changed; running pods keep old code)"
  oc rollout restart -n "$ns" deployment/vllm-server
  if [[ "$OPT_WAIT" -eq 1 ]]; then
    oc rollout status -n "$ns" deployment/vllm-server --timeout=10m
  fi
}

COMMAND=""
OPT_NAMESPACE=""
OPT_ONLY=""
OPT_WAIT=0
FILES=()
GENERATED=()
BEFORE_ROUTE=()
ROUTE_FILES=()
AFTER_ROUTE=()
APPLY_OUTPUT=""
VLLM_TEMPLATE_BEFORE=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    validate | list | diff | apply)
      COMMAND="$1"
      shift
      ;;
    -n)
      [[ $# -ge 2 ]] || die "-n needs a namespace"
      OPT_NAMESPACE="$2"
      shift 2
      ;;
    --only)
      [[ $# -ge 2 ]] || die "--only needs a phase name"
      OPT_ONLY="$2"
      shift 2
      ;;
    --wait)
      OPT_WAIT=1
      shift
      ;;
    -h | --help)
      usage
      exit 0
      ;;
    *)
      die "unknown argument: $1 (try --help)"
      ;;
  esac
done

[[ -n "$COMMAND" ]] || {
  usage
  exit 1
}

validate_vllm_patch
validate_generated_configmaps
collect_files "$OPT_ONLY"
collect_generated "$OPT_ONLY"

if [[ "$COMMAND" == validate ]]; then
  cmd_validate
  exit 0
fi

if [[ "$COMMAND" == list ]]; then
  printf '%s\n' "${FILES[@]}"
  exit 0
fi

require_cmd oc
NS="$(resolve_namespace)"

PHASE_LABEL="${OPT_ONLY:-default}"

if selection_includes_route "${FILES[@]}"; then
  guard_route_phase
fi

preflight_cluster "$NS"

if [[ "$COMMAND" == diff ]]; then
  echo "diff namespace=$NS phase=$PHASE_LABEL (${#FILES[@]} files, ${#GENERATED[@]} generated ConfigMaps)"
  generated_rc=0
  # Bash before 4.4 reads an empty array as an unset variable (set -u).
  if (( ${#GENERATED[@]} > 0 )); then
    run_generated diff "$NS" || generated_rc=$?
  fi
  (( generated_rc <= 1 )) || exit "$generated_rc"
  run_oc diff "$NS" "${FILES[@]}"
  (( generated_rc == 0 )) || exit 1
  echo "diff complete (no differences, or diff shown above)"
  exit 0
fi

echo "apply namespace=$NS phase=$PHASE_LABEL (${#FILES[@]} files, ${#GENERATED[@]} generated ConfigMaps)"
capture_vllm_template_before_apply "$NS"
apply_rc=0
if (( ${#GENERATED[@]} > 0 )); then
  run_generated apply "$NS" || apply_rc=$?
  echo "note: Loki, Alloy, Traefik, container-status and the Grafana data sources read their config only at start. After a change, run oc rollout restart deployment/<name>."
fi
split_route_files "${FILES[@]}"
first_output=""
first_applied=0
if (( apply_rc == 0 && ${#BEFORE_ROUTE[@]} > 0 )); then
  first_applied=1
  run_oc apply "$NS" "${BEFORE_ROUTE[@]}" || apply_rc=$?
  first_output="$APPLY_OUTPUT"
fi
if (( ${#ROUTE_FILES[@]} > 0 )); then
  if (( apply_rc != 0 )); then
    echo "error: the Route was not applied, because an earlier manifest failed" >&2
  else
    if (( ${#BEFORE_ROUTE[@]} > 0 )); then
      wait_for_traefik "$NS" "${BEFORE_ROUTE[@]}" || apply_rc=$?
    else
      wait_for_traefik "$NS" || apply_rc=$?
    fi
    (( apply_rc != 0 )) || run_oc apply "$NS" "${ROUTE_FILES[@]}" || apply_rc=$?
  fi
fi
if (( ${#AFTER_ROUTE[@]} > 0 )); then
  if (( apply_rc != 0 )); then
    echo "error: the NetworkPolicies were not applied, because an earlier manifest failed" >&2
  else
    (( ${#ROUTE_FILES[@]} > 0 )) || guard_route_goes_to_traefik "$NS" || apply_rc=$?
    (( apply_rc != 0 )) || run_oc apply "$NS" "${AFTER_ROUTE[@]}" || apply_rc=$?
    (( apply_rc != 0 )) || note_other_networkpolicies "$NS"
  fi
fi
# After the last batch: a slow restart of vLLM does not stop the Route or the policies.
if (( first_applied )); then
  maybe_restart_vllm_for_patch_configmap "$NS" "$first_output" "${BEFORE_ROUTE[@]}"
fi
if [[ "$OPT_WAIT" -eq 1 && "$apply_rc" -eq 0 ]]; then
  cmd_apply_wait "$NS" "${FILES[@]}"
fi
if [[ "$apply_rc" -ne 0 ]]; then
  exit "$apply_rc"
fi
echo "apply complete"