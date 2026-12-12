---
name: win-loss
description: "Learn from won and lost deals: who buys, what wins, common objections and typical days to close, written as a new version of the team playbook."
---

# Win/loss

Tools: the CRM app MCP (`plan`, `claim_item`, `submit_work`, `query`).

1. Call `plan` and find the `win_loss` item. If there is none, stop: nothing new closed.
2. `claim_item`. The answer lists closed deals and the current playbook.
3. Write the new playbook in markdown: who buys (industry, size, role of the person who decides), what wins,
   common objections and the answers that worked, typical days from first contact to close, warning signs.
   Base every point on the deals listed; say how many deals support it.
4. `submit_work` with `{"playbook": "...", "usage": {...}}`. The app stores the version and updates stage win rates
   once enough deals closed.
