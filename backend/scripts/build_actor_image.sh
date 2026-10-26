#!/bin/sh
# Build the AX-mode agent runtime image, push it to the kind cluster's registry and print the reference to put in
# Settings → AX sandboxes → Agent runtime image (pinned by digest, so actors always run this exact build).
set -eu
cd "$(dirname "$0")/.."
TAG=localhost:5001/af-agent-runtime:$(date +%Y%m%d-%H%M%S)
docker build -q -f actor.Dockerfile -t "$TAG" . >/dev/null
docker push -q "$TAG" >/dev/null
DIGEST=$(docker inspect --format '{{index .RepoDigests 0}}' "$TAG")
echo "$DIGEST"
