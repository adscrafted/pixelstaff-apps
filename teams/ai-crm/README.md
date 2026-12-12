# AI CRM team (OpenBot import pack)

Four agents that do the model work for the AI CRM app in `apps/ai-crm`: CRM Clerk, Deal Desk, Brief Writer, Coach.
Every routine ships inactive. Turn them on after you agree a monthly cap in the app (Budget & outcomes).

## Install

1. Deploy the app (see `apps/ai-crm/README.md`) and sign in.
2. In the app: Settings, Agent tokens, create a token named `ai-crm-team` with scope read+write. Copy it (shown once).
3. In OpenBot: Settings, server settings, Import, choose `pack/openbot-import.json` from a zip of the `pack/` folder.
4. Add three MCP servers in OpenBot and give all four agents access:

| Name | URL | Header |
|---|---|---|
| AI CRM | `https://<your-app>/mcp` | `Authorization: Bearer crm_...` (the token from step 2) |
| Gmail | `https://mcp.pixelstaff.ai/gmail/mcp` | `Authorization: Bearer psk_...` (your PixelStaff key) |
| Google Calendar | `https://mcp.pixelstaff.ai/google-calendar/mcp` | `Authorization: Bearer psk_...` |

The import format has no field for MCP entries yet, so they are listed here instead of inside the pack.

5. Check each routine's time zone matches the app's `APP_TIMEZONE` (the pack uses America/New_York), then turn the
   routines on.

## Routines

| Agent | Routine | When |
|---|---|---|
| CRM Clerk | Organize new conversations | Hourly at :10 (the app reads mail on the hour) |
| Deal Desk | Work today's plan | Daily 06:00 |
| Deal Desk | Run requested items ("run now" in the app) | Hourly at :25 |
| Brief Writer | Morning brief, then answer queued Ask-box questions | Daily 06:30 |
| Coach | Weekly win/loss | Monday 05:00 |

## Safety

Agents never touch the database: they call the app's MCP tools and the app enforces proof, locks, privacy, undo and
the budget. The app's Gmail adapter has an allow-list of read and draft tools, so nothing can be sent even if an
agent tries.
