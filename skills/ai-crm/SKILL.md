---
name: ai-crm
description: "Deploy and operate the self-hosted AI CRM (apps/ai-crm): run it locally, deploy it to the user's own Railway project, connect mail and calendar through PixelStaff, create agent tokens, import CSVs, load sample data, check the budget and read the brief. Use when the user asks to set up, deploy, update or run their AI CRM, or asks a question the CRM can answer (pipeline, follow-ups, spend)."
---

# AI CRM

The app lives in `apps/ai-crm` of the pixelstaff-apps repo. It is a Starlette app on Postgres 16. Every surface
(web, CLI, REST, MCP) calls the same action catalog, so the CLI can do anything the owner can.

## Rules

- Never send email. The app cannot send; do not work around that with another mail tool.
- Never print, commit or paste keys (`psk_`, `crm_`, `adm_`, `sk-ant-`, Resend). Put them in `.env` or Railway
  variables only. `.env` is git-ignored.
- Deploys go to the user's own Railway account and need the user's yes before `./deploy.sh` without `--dry-run`.
- Turning on the hourly schedule or a backfill costs money: show the estimate the app prints and get a yes first.

## Run locally

```sh
cd apps/ai-crm
cp .env.example .env              # ask the user for PIXELSTAFF_API_KEY; others optional
docker compose up --build -d
curl -s localhost:8000/health     # {"ok": true}
docker compose logs app | grep "admin token"
```

Without Docker: Postgres 16 running, `python3.12 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt`,
`createdb crm`, then `DATABASE_URL=postgresql://localhost/crm .venv/bin/uvicorn crm.web:app`.

## Deploy to Railway

1. `railway whoami` (ask the user to run `railway login` if it fails).
2. `./deploy.sh --dry-run` with `PIXELSTAFF_API_KEY` and `OWNER_EMAIL` set; check the printed commands and the test
   run.
3. After the user's yes: `./deploy.sh`. It sets `RAILWAY_DOCKERFILE_PATH=Dockerfile` and
   `DATABASE_URL=${{Postgres.DATABASE_URL}}`. Do not add a `railway.json`.
4. `railway logs --service app` shows the one-time admin token. Hand it to the user; do not store it.
5. Re-run `./deploy.sh` to update; data stays.

## Operate (CLI)

Run inside the app container or with `DATABASE_URL` set: `python -m crm.cli <command>`.

| Task | Command |
|---|---|
| Overview | `status`, `brief`, `plan`, `pipeline`, `spend`, `runs` |
| Set our company | `company "<name>" <domain> "<what we sell>"` |
| Outcomes and cap | `outcomes "<sentence>"`, `budget <dollars per month>` |
| Mail and calendar | `connect mail`, `connect calendar`, `connections` |
| Agent token | `token create ai-crm-team write` (shown once), `token list`, `token revoke <name>` |
| Import CSVs | `import companies.csv people.csv deals.csv` (dry run), then add `--yes` |
| Undo a run | `runs`, then `undo <run id>` |
| Questions | `ask "<question>"` (needs ANTHROPIC_API_KEY), `query "<select>"` |
| Sample data | `sample load`, `sample clear` |
| Schedule | `schedule on` (prints cost), then `schedule on --yes` |
| Any action | `call <action> '<json args>'` |

## Connect the agent team

Import `teams/ai-crm/pack` into OpenBot and add three MCP servers: the app (`https://<app>/mcp`,
`Bearer crm_...`), `https://mcp.pixelstaff.ai/gmail/mcp` and `https://mcp.pixelstaff.ai/google-calendar/mcp`
(`Bearer psk_...`). Routines ship inactive; turn them on after outcomes and a cap are set.

## Troubleshooting

- `401` on `/mcp` or `/v1`: the `crm_` token is missing, revoked or read-only for a write action.
- Brief says the budget is used: raise the cap (`budget <dollars>`) or wait for tomorrow's slice.
- Mail not read: `connections` shows `needs_reconnect`; run `connect mail` and open the link it returns.
- Tests: `createdb crm_test && .venv/bin/python -m pytest`.
