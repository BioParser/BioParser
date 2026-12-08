#!/usr/bin/env bash
# Apply or diff BioParser OKD manifests for the course cluster (biogpt-ohtu-s2026).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MANIFESTS="${ROOT}/manifests"

# This repo's OKD manifests target one namespace and Route host. Override namespace with -n if needed.
DEFAULT_OKD_NAMESPACE="biogpt-ohtu-s2026"
EXPECTED_ROUTE_HOST="bioparser-biogpt-ohtu-s2026.ext.okd-cs-test-0.k8s.cs.helsinki.fi"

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
  --only PHASE   config | storage | services | core | app | redis | route | vllm
                 (default: every manifest below; validate ignores --only)
  --wait         After apply, run oc rollout status for touched Deployments (10m timeout each)

Phases apply in this order (default apply uses the full list):
  1. config      bioparser-configmap.yaml, vllm CPU patch ConfigMap
  2. storage     PersistentVolumeClaims
  3. services    Services and ImageStreams
  4. core        postgres, all manifests/vllm/*.yaml, mineru Deployments
  5. app         API and worker Deployments
  6. redis       redis Deployment
  7. route       api-route.yaml (course host for ${DEFAULT_OKD_NAMESPACE})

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
      core_tmp="$(mktemp)"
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
    route)
      emit_required_files "$MANIFESTS/api/api-route.yaml"
      ;;
    *)
      echo "error: unknown phase: $phase (use config|storage|services|core|app|redis|route|vllm)" >&2
      return 1
      ;;
  esac
}

files_default() {
  local tmp combined phase
  tmp="$(mktemp)"
  combined="$(mktemp)"
  for phase in config storage services core app redis route; do
    files_for_phase "$phase" >>"$tmp" || { rm -f "$tmp" "$combined"; return 1; }
  done
  awk 'NF && !seen[$0]++' "$tmp" >"$combined"
  cat "$combined"
  rm -f "$tmp" "$combined"
}

collect_files() {
  local phase="${1:-}"
  local list_tmp
  list_tmp="$(mktemp)"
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
  vllm_list_tmp="$(mktemp)"
  gather_vllm_yamls >"$vllm_list_tmp" || { rm -f "$vllm_list_tmp"; die "no YAML under manifests/vllm"; }
  first_vllm="$(head -1 "$vllm_list_tmp")"
  rm -f "$vllm_list_tmp"
  [[ "$first_vllm" == "$MANIFESTS/vllm/vllm-cpu-patch-configmap.yaml" ]] \
    || die "vllm-cpu-patch-configmap.yaml must sort before vllm-deployment.yaml under manifests/vllm/"
}

cmd_validate() {
  validate_vllm_patch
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
collect_files "$OPT_ONLY"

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
  echo "diff namespace=$NS phase=$PHASE_LABEL (${#FILES[@]} files)"
  run_oc diff "$NS" "${FILES[@]}"
  echo "diff complete (no differences, or diff shown above)"
  exit 0
fi

echo "apply namespace=$NS phase=$PHASE_LABEL (${#FILES[@]} files)"
capture_vllm_template_before_apply "$NS"
apply_rc=0
run_oc apply "$NS" "${FILES[@]}" || apply_rc=$?
maybe_restart_vllm_for_patch_configmap "$NS" "$APPLY_OUTPUT" "${FILES[@]}"
if [[ "$OPT_WAIT" -eq 1 && "$apply_rc" -eq 0 ]]; then
  cmd_apply_wait "$NS" "${FILES[@]}"
fi
if [[ "$apply_rc" -ne 0 ]]; then
  exit "$apply_rc"
fi
echo "apply complete"