---
name: pipeline-question
description: "Answer a plain-language question about the pipeline with one read-only query against the CRM, then explain the rows in two sentences."
---

# Pipeline question

Tools: the CRM app MCP (`schema`, `query`, `context`, `pipeline`).

1. Call `schema` once to see the read-only tables.
2. Write one SELECT that answers the question. No writes, no comments, one statement; the app refuses anything else
   and caps rows at 200.
3. Run it with `query`. If it is refused, read the reason and fix the query.
4. Answer in two sentences from the rows, with the key numbers. Say when the data does not cover the question.
5. For a question about one account, use `context` with its domain or a person's email instead of a query.
