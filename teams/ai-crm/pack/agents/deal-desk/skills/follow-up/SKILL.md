---
name: follow-up
description: "Write the follow-up email that moves an open deal forward: keep promises we made, answer what they are waiting for, or restart a quiet deal, as a draft only."
---

# Follow-up

Tools: the CRM app MCP (`claim_item`, `submit_work`, `context`). Read-only context from Gmail
(https://mcp.pixelstaff.ai/gmail/mcp: `get_thread`) when the account text is not enough.

1. `claim_item`. If `stop: true`, stop. If `existing_draft` is set, the work was started before: submit that same
   draft again, do not write a new one.
2. Read the reason: they are waiting on us, a promise is overdue, or the deal has gone quiet.
3. Write one email draft that does the single most useful thing: deliver what we promised, answer their open
   question, or offer a concrete next step. Under 150 words. Refer to their own words.
4. If the draft needs a fact only a person has (a price, a date, a yes from someone), do not invent it. Submit a
   `question` for the owner instead: `{"question": {"text": "...", "context": "..."}}`.
5. `submit_work` with the draft (or the question) and your usage.
