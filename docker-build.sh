#!/usr/bin/env bash
# Build and tag the two tier images (hosting plan §2):
#   kucatoo-code:slim — Micro/Basic (no torch, ~600–800 MB)
#   kucatoo-code:full — Plus/Pro + the operator's own instance (~2.5–3 GB)
# Push:  docker push kucatoo-code:slim && docker push kucatoo-code:full
set -e
cd "$(dirname "$0")"
echo "Building kucatoo-code:slim ..."
docker build --build-arg BUILD=slim -t kucatoo-code:slim .
echo "Building kucatoo-code:full ..."
docker build --build-arg BUILD=full -t kucatoo-code:full .
echo "Done. Push: docker push kucatoo-code:slim && docker push kucatoo-code:full"
