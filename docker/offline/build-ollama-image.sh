#!/usr/bin/env bash
# Builds the AI image: Ollama with the model already inside, so the server
# needs no internet (no "ollama pull" on first start).
#
#   docker/offline/build-ollama-image.sh
#
# Options (environment variables):
#   AI_MODEL=qwen3.5:4b          the model to put in the image
#   OLLAMA_BASE=ollama/ollama:X  the Ollama version (pinned: a newer model may
#                                need a newer Ollama than an older image has)
#   OLLAMA_MODELS_VOLUME=v       Docker volume that already holds the model
#                                (default: the first volume that has it; if
#                                none does, the model is pulled into a new
#                                one, which needs internet on THIS machine)
#   PLATFORM=linux/amd64
#
# Result: the image paperless-ollama:<model with ":" replaced by "-">, used by
# docker-compose.ollama.yml. export-bundle.sh calls this script.
set -euo pipefail

AI_MODEL="${AI_MODEL:-qwen3.5:4b}"
OLLAMA_BASE="${OLLAMA_BASE:-ollama/ollama:0.40.16}"
OLLAMA_IMAGE="${OLLAMA_IMAGE:-paperless-ollama:${AI_MODEL//:/-}}"
PLATFORM="${PLATFORM:-linux/amd64}"
volume="${OLLAMA_MODELS_VOLUME:-}"
manifest="models/manifests/registry.ollama.ai/library/${AI_MODEL%%:*}/${AI_MODEL#*:}"

# Git Bash on Windows would rewrite the /paths inside the docker commands.
export MSYS_NO_PATHCONV=1

step() { printf '\n==> %s\n' "$*"; }

docker pull --platform "$PLATFORM" "$OLLAMA_BASE"

has_model() {
  docker run --rm --entrypoint test -v "$1:/m:ro" "$OLLAMA_BASE" -f "/m/$manifest" 2>/dev/null
}

default_volume="ollama_models_${AI_MODEL//[:.]/_}"
if [ -z "$volume" ]; then
  # The volume a previous run of this script made, then any volume that has it.
  for v in "$default_volume" $(docker volume ls -q); do
    if docker volume inspect "$v" >/dev/null 2>&1 && has_model "$v"; then volume="$v"; break; fi
  done
fi
volume="${volume:-$default_volume}"

if ! has_model "$volume"; then
  step "Pulling $AI_MODEL into volume $volume (needs internet)"
  docker volume create "$volume" >/dev/null
  # The image's entrypoint is "ollama", so name the shell explicitly.
  docker run --rm --entrypoint sh -v "$volume:/root/.ollama" "$OLLAMA_BASE" -c '
    ollama serve >/tmp/serve.log 2>&1 &
    for i in $(seq 1 60); do ollama list >/dev/null 2>&1 && break; sleep 1; done
    ollama pull "$0"' "$AI_MODEL"
  has_model "$volume" || { echo "ERROR: $AI_MODEL is not in volume $volume after the pull." >&2; exit 1; }
fi

step "Building $OLLAMA_IMAGE from $OLLAMA_BASE + $AI_MODEL (volume $volume)"
docker rm -f paperless-ollama-build >/dev/null 2>&1 || true
# Only the models: Ollama creates its own key pair on first start.
docker run --name paperless-ollama-build -v "$volume:/src:ro" \
  --entrypoint sh "$OLLAMA_BASE" -c 'mkdir -p /root/.ollama && cp -a /src/models /root/.ollama/'
docker commit \
  --change 'ENTRYPOINT ["/bin/ollama"]' \
  --change 'CMD ["serve"]' \
  --change 'ENV OLLAMA_HOST=0.0.0.0:11434' \
  --change 'ENV OLLAMA_KEEP_ALIVE=-1' \
  --change 'ENV OLLAMA_CONTEXT_LENGTH=8192' \
  --change "LABEL org.opencontainers.image.description=\"$OLLAMA_BASE with $AI_MODEL for the archive AI\"" \
  paperless-ollama-build "$OLLAMA_IMAGE"
docker rm paperless-ollama-build >/dev/null

step "Done: $OLLAMA_IMAGE"
docker image ls "${OLLAMA_IMAGE%%:*}"
