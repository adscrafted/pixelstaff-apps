# PixelStaff apps

Small, self-hosted apps that pair with PixelStaff agent teams. Each app is yours: you deploy it to your own account,
your data stays in your own database, and the agents do the model work on your own OpenBot.

| App | What it does | Folder |
|---|---|---|
| AI CRM | A CRM that fills itself from your mail and calendar, proves every value with a quote, drafts replies and follow-ups (never sends), and spends model money only up to a monthly cap. | [apps/ai-crm](apps/ai-crm), team pack [teams/ai-crm](teams/ai-crm), Claude Code skill [skills/ai-crm](skills/ai-crm) |

## Layout

- `apps/<app>/`: the web app (Python 3.12, Starlette, Postgres), Dockerfile, docker-compose.yml, deploy.sh, tests.
- `teams/<app>/`: the OpenBot import pack (`pack/openbot-import.json` plus skills) and a marketplace listing.
- `skills/<app>/SKILL.md`: a Claude Code skill that deploys and operates the app for you.

## Quick start (AI CRM)

```sh
cd apps/ai-crm
cp .env.example .env          # fill PIXELSTAFF_API_KEY at least
docker compose up --build     # app on http://localhost:8000, admin token in the log
```

Deploy to your own Railway project: `./deploy.sh` (see [apps/ai-crm/README.md](apps/ai-crm/README.md)).

## License

MIT, see [LICENSE](LICENSE).
