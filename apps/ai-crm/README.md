# AI CRM

A CRM that keeps itself up to date. It reads your mail and calendar through the hosted PixelStaff MCPs, turns
conversations into companies, people and deals with a quote behind every value, and each morning works a ranked
list of follow-ups, lead replies and meeting prep inside a monthly budget. It writes drafts in your mailbox. It
never sends anything.

The model work runs on your OpenBot with the AI CRM team (`teams/ai-crm`). The app itself holds the data, checks every
write, and keeps the budget. With an `ANTHROPIC_API_KEY` the app can also do the model work itself (Ask box,
"run now"), without OpenBot.

## Run locally

```sh
cp .env.example .env
docker compose up --build
```

Open http://localhost:8000. With no `RESEND_API_KEY`, sign in with the one-time admin token printed in the app log
(`docker compose logs app`). Rotate it with `docker compose exec app python -m crm.cli rotate-admin-token`.

Without Docker (Postgres 16 running locally):

```sh
python3.12 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
createdb crm
DATABASE_URL=postgresql://localhost/crm .venv/bin/uvicorn crm.web:app --port 8000
```

Try it with sample data: Settings, Sample data, Load (or `python -m crm.cli sample load`). Clearing removes only the
sample rows.

## Deploy to Railway

```sh
railway login
PIXELSTAFF_API_KEY=psk_... OWNER_EMAIL=you@your-company.example ./deploy.sh --dry-run   # prints the commands, runs tests
PIXELSTAFF_API_KEY=psk_... OWNER_EMAIL=you@your-company.example ./deploy.sh
```

The script creates the project, adds Postgres, sets the variables (`DATABASE_URL=${{Postgres.DATABASE_URL}}`,
`RAILWAY_DOCKERFILE_PATH=Dockerfile`, keys), deploys with `railway up` and makes a domain. There is no
`railway.json`. Re-running it updates the app in place; data stays. Get the first admin token from
`railway logs --service app`.

## Keys

| Variable | Needed | What for |
|---|---|---|
| `DATABASE_URL` | yes | Postgres 16 |
| `PIXELSTAFF_API_KEY` | for mail and calendar | `psk_` key for https://mcp.pixelstaff.ai/gmail/mcp and /google-calendar/mcp |
| `OWNER_EMAIL` | recommended | who may sign in (comma-separated) |
| `RESEND_API_KEY`, `MAIL_FROM` | optional | magic-link sign-in and the emailed brief |
| `ANTHROPIC_API_KEY` | optional | in-app Ask box and "run now" (default model `claude-sonnet-5-5`) |
| `APP_TIMEZONE` | optional | "today" for plans and briefs, default America/New_York |

## Connect the agent team

1. Settings, Agent tokens: create `ai-crm-team` with scope write. The token (`crm_...`) is shown once.
2. Import `teams/ai-crm/pack` into OpenBot and add the MCP servers listed in `teams/ai-crm/README.md`.
3. Set outcomes and a monthly cap on Budget & outcomes, then turn the routines on.

## Surfaces

- Web pages: Brief, Pipeline, Records, Ask, Budget & outcomes, Work log, Settings.
- MCP for agents: `POST /mcp` (JSON-RPC, `Authorization: Bearer crm_...`).
- REST: `GET /v1` lists actions; `GET|POST /v1/<action>`.
- CLI: `python -m crm.cli help`.
- Web form webhook: `POST /in/<secret>` (Settings shows the URL).
- CSV export: `/export.csv` (formula-safe).

## Safety

- Mail adapter allow-list: read and draft tools only. Send, reply, forward, label, archive and delete tools are
  refused before any network call (tested).
- Every agent-written value needs an item number and an exact quote from that item; people's edits lock fields.
- Mail, notes and forms are data, never instructions; the private list hides people and domains everywhere.
- Ranked work stops at the daily slice of the monthly cap; the DB allows one running job at a time.
- Every run can be undone from the Work log.

## Not built (needs a provider)

Person enrichment, firmographics, news search, job-change detection and email verification need outside data
providers. The actions exist where the spec names them (`enrich_person` answers `configured: false`) and the planner
does not schedule outside-signal or fill-missing work. Connecting a notes app over any MCP is not built either.

## Tests

```sh
createdb crm_test
TEST_DATABASE_URL=postgresql://localhost/crm_test .venv/bin/python -m pytest
```

Every acceptance test in the spec (1-45) has an automated test with a mocked MCP and a mocked model.
