---
name: meeting-prep
description: "Write a one-page prep for an upcoming external meeting: goal, who is coming, where the deal stands, open objections and promises, questions to ask and risks."
---

# Meeting prep

Tools: the CRM app MCP (`claim_item`, `submit_work`, `context`), Google Calendar read
(https://mcp.pixelstaff.ai/google-calendar/mcp: `list_events`) to confirm the time.

1. `claim_item`. If `stop: true`, stop. If the app answers that the meeting is gone, move on.
2. Read the meeting (title, time, attendees, notes) and the account text.
3. Write the prep with these sections, each a few lines: Goal, People (name, title, role, what they care about),
   Where we are (deal stage, amount, last contact), Open objections, Open promises (ours and theirs), Questions to
   ask, Risks.
4. `submit_work` with `{"prep": {"Goal": "...", ...}, "usage": {...}}`. The app puts the page on the account's
   timeline.
