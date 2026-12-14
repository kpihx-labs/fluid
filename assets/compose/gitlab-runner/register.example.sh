#!/usr/bin/env bash
# Manual GitLab Runner register example (NOT called by fluid setup).
# Official flow: GitLab UI → group Runners → Create group runner
#   → set description + tags = infras.json key → Create runner → copy token
# Then on the carrier (host gitlab-runner binary OR docker exec):
#
#   export TOKEN='glrt-…'   # from UI, once
#   TAG=node-a    # MUST equal assets/infras.json key for this host
#   sudo gitlab-runner register --non-interactive \
#     --url https://gitlab.com \
#     --token "$TOKEN" \
#     --executor docker \
#     --docker-image docker:24 \
#     --description "$TAG"
#
# See references/deploy-on-infra.md §6. Do not invent pool tags.
set -euo pipefail
echo "register.example.sh is documentation only — copy the commands above." >&2
exit 2
