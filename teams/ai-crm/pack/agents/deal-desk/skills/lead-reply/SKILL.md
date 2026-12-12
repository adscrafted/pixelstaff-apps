---
name: lead-reply
description: "Answer a new inbound lead: score how well they fit what we sell, spot vendors, job seekers and spam, and write a short reply draft the owner can send."
---

# Lead reply

Tools: the CRM app MCP (`claim_item`, `submit_work`, `context`).

1. `claim_item` with the plan item id. If the answer has `stop: true`, stop for the day.
2. Read the person, their message (`reply_to.text`) and the account text. Our company and what we sell are in the
   account text and the standing instructions.
3. Decide fit: a score from 0 to 100 and two or three short reasons.
4. If it is not a lead (a vendor pitch, a job seeker, spam), submit `not_lead` with the reason and no draft.
5. Otherwise write a reply draft: answer their question first, one clear next step (a call with two time options,
   or the one thing we need from them), under 120 words, plain text, no claims the account text does not support.
6. `submit_work` with `result`: `{"fit": {"score": 72, "reasons": [...]}, "draft": {"subject": "Re: ...",
   "body": "..."}, "usage": {...}}`.

The app saves the draft in the owner's mailbox drafts. Nothing is sent.
