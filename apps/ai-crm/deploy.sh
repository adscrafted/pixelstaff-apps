#!/usr/bin/env bash
# Deploy the AI CRM to your own Railway project with the railway CLI. Re-running updates in place; data stays.
# Usage: ./deploy.sh [--dry-run]
# Needs: railway CLI logged in (railway login). Reads PIXELSTAFF_API_KEY, OWNER_EMAIL and optional
# ANTHROPIC_API_KEY, RESEND_API_KEY, APP_TIMEZONE from the environment or .env. No railway.json is used:
# Railway is pointed at the Dockerfile with the RAILWAY_DOCKERFILE_PATH variable.
set -euo pipefail
cd "$(dirname "$0")"

DRY=0
[ "${1:-}" = "--dry-run" ] && DRY=1
[ -f .env ] && set -a && . ./.env && set +a

PROJECT="${RAILWAY_PROJECT:-ai-crm}"
SERVICE="${RAILWAY_SERVICE:-app}"

run() {
  if [ "$DRY" = 1 ]; then
    # print the command with secret values masked
    printf '+'; for a in "$@"; do case "$a" in *KEY=?*|*TOKEN=?*) printf ' %s' "${a%%=*}=***";; *) printf ' %q' "$a";; esac; done; echo
  else
    "$@"
  fi
}

echo "== offline tests"
${CRM_TEST_CMD:-python -m pytest -q}

echo "== railway"
if [ "$DRY" = 1 ] || ! railway status >/dev/null 2>&1; then
  run railway init --name "$PROJECT"
fi
if [ "$DRY" = 1 ] || ! railway variables --service Postgres >/dev/null 2>&1; then
  run railway add --database postgres
fi
run railway add --service "$SERVICE" || true
VARS=(
  --set 'DATABASE_URL=${{Postgres.DATABASE_URL}}'
  --set "RAILWAY_DOCKERFILE_PATH=Dockerfile"
  --set "APP_TIMEZONE=${APP_TIMEZONE:-America/New_York}"
  --set "PIXELSTAFF_API_KEY=${PIXELSTAFF_API_KEY:-}"
)
[ -n "${OWNER_EMAIL:-}" ] && VARS+=(--set "OWNER_EMAIL=$OWNER_EMAIL")
[ -n "${ANTHROPIC_API_KEY:-}" ] && VARS+=(--set "ANTHROPIC_API_KEY=$ANTHROPIC_API_KEY")
[ -n "${RESEND_API_KEY:-}" ] && VARS+=(--set "RESEND_API_KEY=$RESEND_API_KEY")
run railway variables --service "$SERVICE" "${VARS[@]}"
run railway up --service "$SERVICE" --detach
run railway domain --service "$SERVICE"
echo "== done. First start prints a one-time admin token in the logs: railway logs --service $SERVICE"
