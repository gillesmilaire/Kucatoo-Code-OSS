#!/usr/bin/env bash
# Build and tag the two tier images (hosting plan §2):
#   kucatoo-code:slim — Micro/Basic (no torch, ~600–800 MB)
#   kucatoo-code:full — Plus/Pro + the operator's own instance (~2.5–3 GB)
# Push to the fly.io registry (after building):
#   flyctl auth docker
#   docker tag kucatoo-code:slim registry.fly.io/kucatoo-code:slim
#   docker tag kucatoo-code:full registry.fly.io/kucatoo-code:full
#   docker push registry.fly.io/kucatoo-code:slim
#   docker push registry.fly.io/kucatoo-code:full
set -e
cd "$(dirname "$0")"
echo "Building kucatoo-code:slim ..."
docker build --build-arg BUILD=slim -t kucatoo-code:slim .
echo "Building kucatoo-code:full ..."
docker build --build-arg BUILD=full -t kucatoo-code:full .
echo "Done building. Now tag + push to the fly.io registry:"
echo "  flyctl auth docker"
echo "  docker tag kucatoo-code:slim registry.fly.io/kucatoo-code:slim"
echo "  docker tag kucatoo-code:full registry.fly.io/kucatoo-code:full"
echo "  docker push registry.fly.io/kucatoo-code:slim"
echo "  docker push registry.fly.io/kucatoo-code:full"
