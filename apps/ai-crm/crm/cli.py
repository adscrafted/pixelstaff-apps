"""CLI: python -m crm.cli <command> [args]. Runs as the owner (a person), through the same action catalog.

  status | brief | plan | pipeline | spend | budget | runs | connections | schema
  records <companies|people|deals> | show <company|person|deal> <id> | context <domain|email|id>
  outcomes "<sentence>" | budget <dollars> | instruct "<rule>" | connect <mail|calendar> | job <observe|organize|brief>
  import <companies.csv> [people.csv] [deals.csv] [--yes] | undo <run id> | ask "<question>" | query "<select>"
  token create <name> <read|write> | token revoke <name> | token list
  schedule <on|off> [--yes] | company <name> <domain> ["what we sell"] | sample <load|clear>
  rotate-admin-token | migrate | worker | call <action> '<json args>'
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from . import actions, auth, config, db, jobs
from .records import Actor, Refused

ME = Actor("person", config.env("OWNER_EMAIL", "cli").split(",")[0].strip() or "cli")


def out(v) -> None:
    print(json.dumps(v, indent=2, default=str))


def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    db.connect(config.env("DATABASE_URL"))
    c, a = argv[0], argv[1:]
    yes = "--yes" in a
    a = [x for x in a if x != "--yes"]
    call = lambda name, **kw: out(actions.call(name, kw, ME))      # noqa: E731
    try:
        simple = {"status": "status", "brief": "brief", "plan": "plan", "pipeline": "pipeline", "spend": "spend",
                  "runs": "runs", "schema": "schema"}
        if c in simple and not a:
            call(simple[c])
        elif c == "budget":
            call("set_monthly_cap", dollars=float(a[0])) if a else call("spend")
        elif c == "connections":
            out(actions.call("status", {}, ME)["connections"])
        elif c == "records":
            call("list", entity=a[0] if a else "companies")
        elif c == "show":
            call("record", entity=a[0], id=int(a[1]))
        elif c == "context":
            print(actions.call("context", {"ref": a[0]}, ME)["text"])
        elif c == "outcomes":
            call("set_outcomes", text=" ".join(a))
        elif c == "instruct":
            call("add_instruction", text=" ".join(a))
        elif c == "connect":
            call("connect", kind=a[0])
        elif c == "job":
            call("run_job", kind=a[0])
        elif c == "import":
            files = {}
            for p in a:
                for k in ("companies", "people", "deals"):
                    if k in Path(p).name.lower():
                        files[k] = Path(p).read_text()
            call("import_csv", files=files, confirm=yes)
        elif c == "undo":
            call("undo", run_id=int(a[0]))
        elif c == "ask":
            call("ask", question=" ".join(a))
        elif c == "query":
            call("query", sql=" ".join(a))
        elif c == "token":
            {"create": lambda: call("token_create", name=a[1], scope=a[2]),
             "revoke": lambda: call("token_revoke", name=a[1]), "list": lambda: call("token_list")}[a[0]]()
        elif c == "schedule":
            call("schedule", on=a[0] == "on", confirm=yes)
        elif c == "company":
            call("settings_set", values={"company_name": a[0], "domain": a[1], **({"what_we_sell": a[2]} if len(a) > 2
                                                                                  else {})})
        elif c == "sample":
            call("sample", do=a[0])
        elif c == "rotate-admin-token":
            auth.rotate_admin_token()
        elif c == "migrate":
            print("Migrations applied.")
        elif c == "worker":
            jobs.schedule_tick()
            while (r := jobs.run_one()):
                out(r)
        elif c == "call":
            call(a[0], **(json.loads(a[1]) if len(a) > 1 else {}))
        else:
            print(__doc__)
            return 2
    except Refused as e:
        print(f"Refused: {e}", file=sys.stderr)
        return 1
    except (IndexError, ValueError, KeyError):
        print(__doc__)
        return 2
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
