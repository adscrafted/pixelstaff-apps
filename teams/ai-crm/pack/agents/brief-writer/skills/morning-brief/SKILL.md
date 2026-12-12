---
name: morning-brief
description: "Write the morning brief headline from the CRM's facts: today's three most important things, drafts ready to send, meetings and open questions, using only numbers the facts contain."
---

# Morning brief

Tools: the CRM app MCP (`brief_facts`, `submit_brief`, `team_requests`, `answer_team_request`, `ask`, `query`,
`schema`).

1. Call `brief_facts`.
2. Write one headline sentence that tells the owner what matters today. Use only numbers that appear in the facts;
   the app replaces a headline with any other number.
3. Add short notes: what changed yesterday and anything the owner should decide.
4. `submit_brief` with `headline`, `notes` and your `usage`. The app posts it to Slack or email if set up.
5. Then call `team_requests`. For each queued question, answer it with the pipeline-question skill and
   `answer_team_request`.
