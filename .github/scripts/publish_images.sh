#!/usr/bin/env bash
# Publish every application image, or leave the registry unchanged.
# Each image is built before any push. Floating tags move only after every sha
# tag push succeeds, and only when this commit is still the tip of main.
# api:latest moves last, because staging imports that tag on its own schedule.

set -euo pipefail

prefix=ghcr.io/bioparser/bioparser
: "${SHA:?}"

# Registry cache export (--cache-to=type=registry) requires the docker-container Buildx driver.
builder_name="bioparser-publish-$$"
created_builder=false
use_container_builder=false
cleanup_builder() {
  if [[ "${created_builder}" == "true" ]]; then
    created_builder=false
    docker buildx rm "${builder_name}" >/dev/null 2>&1 || true
  fi
}
trap cleanup_builder EXIT
trap 'cleanup_builder; exit 130' INT
trap 'cleanup_builder; exit 143' TERM

if docker buildx create --name "${builder_name}" --driver docker-container >/dev/null 2>&1; then
  created_builder=true
  if docker buildx inspect --builder "${builder_name}" --bootstrap >/dev/null 2>&1; then
    use_container_builder=true
  else
    echo "warning: buildx docker-container bootstrap failed; falling back to default builder" >&2
  fi
else
  echo "warning: buildx docker-container creation failed; falling back to default builder" >&2
fi

specs=$(cat <<EOF
parser-worker|docker/parser-worker.Dockerfile||${SHA}|latest
extractor-worker|docker/extractor-worker.Dockerfile||${SHA}|latest
migrate|docker/migrate.Dockerfile||${SHA}|latest
mineru|docker/mineru.Dockerfile|cpu|${SHA}-cpu|cpu
api|docker/api.Dockerfile||${SHA}|latest
EOF
)

while IFS='|' read -r name file target sha_tag float_tag; do
  [[ -z "${name}" ]] && continue
  cache_ref="${prefix}/${name}:buildcache${target:+-${target}}"
  args=(buildx build --load)
  if [[ "${use_container_builder}" == "true" ]]; then
    args+=(--builder "${builder_name}" --cache-from "type=registry,ref=${cache_ref}" --cache-to "type=registry,ref=${cache_ref},mode=max")
  else
    args+=(--cache-from "type=registry,ref=${cache_ref}")
  fi
  args+=(-f "${file}" -t "${prefix}/${name}:${sha_tag}")
  if [[ -n "${target}" ]]; then
    args+=(--target "${target}")
  fi
  docker "${args[@]}" .
done <<< "${specs}"

while IFS='|' read -r name file target sha_tag float_tag; do
  [[ -z "${name}" ]] && continue
  docker push "${prefix}/${name}:${sha_tag}"
done <<< "${specs}"

tip=$(gh api "repos/${GITHUB_REPOSITORY}/commits/main" --jq .sha)
if [[ "${tip}" != "${SHA}" ]]; then
  echo "This commit is no longer the tip of main. Floating tags stay put."
  exit 0
fi

while IFS='|' read -r name file target sha_tag float_tag; do
  [[ -z "${name}" ]] && continue
  docker tag "${prefix}/${name}:${sha_tag}" "${prefix}/${name}:${float_tag}"
  docker push "${prefix}/${name}:${float_tag}"
done <<< "${specs}"
