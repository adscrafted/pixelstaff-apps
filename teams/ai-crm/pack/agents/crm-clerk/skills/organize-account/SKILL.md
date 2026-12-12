---
name: organize-account
description: "Turn one company's new emails, meetings, notes and forms into correct CRM records: deals, stages, amounts, people's titles and roles, promises and buying signals, each backed by an exact quote."
---

# Organize one account

Tools: the CRM app MCP (`next_company`, `submit_organize`, `context`).

## Loop

1. Call `next_company`. If `packet` is null, stop: nothing is new.
2. Read the packet: the company, its deals, people, open promises, our company and what we sell, the stage list,
   standing instructions, and the new items. Each item has a number `n`, who wrote it (`they wrote` or `we wrote`),
   its subject and text.
3. Write facts. Each fact cites `item` (the item number) and `quote` (exact words copied from that item's text).
   Kinds:
   - `company`: relationship, summary, industry, size, location.
   - `deal`: `"deal": "new"` (or a short key like `"new-pilot"` for a second new deal in the same pass, or an
     existing deal id) with one field: name, stage, status, amount (US dollars), expected_close (YYYY-MM-DD),
     next_step, health (good, watch, at risk, stalled), waiting_on_us (true when they asked us for something we
     have not done), why, summary.
   - `person`: by email only; title, role (champion, decision maker, blocker, user, influencer, other), name, phone.
   - `promise`: something WE promised in a `we wrote` item, with a title and a due date if one is stated.
   - `signal`: budget, timeline, competitor, objection, need or other, with a short text.
4. Only open a deal when the items show buying intent: a request for pricing, a proposal, a trial, a purchase
   question. A single hello is not a deal.
5. Use only stage names from the packet's list. Never move a stage backwards without a quote that says so.
6. Call `submit_organize` with `company_id`, `facts`, `upto` from the packet and your `usage`.
7. Read the answer. Refused facts say why (no quote, locked, unknown stage). Do not resubmit a refused fact unless
   you can fix it with a correct quote.
8. Go back to step 1 until the queue is empty.

## Example fact

```json
{"kind": "deal", "deal": "new", "field": "amount", "value": 24000, "item": 812,
 "quote": "our budget is about $24,000 a year"}
```
