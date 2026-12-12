"""Job queue in Postgres. One running job across every process (a unique index refuses a second); a job whose
process died is requeued after 5 minutes without a heartbeat. The scheduler only enqueues, with a dedupe key per
period, so restarts and several instances never double-run."""
from __future__ import annotations

import json
import threading
import traceback
from datetime import timedelta

import psycopg

from . import config
from .db import js, one, q, val

DEAD_AFTER = timedelta(minutes=5)
HANDLERS: dict = {}


def handler(kind: str):
    def deco(f):
        HANDLERS[kind] = f
        return f
    return deco


def enqueue(kind: str, payload: dict | None = None, dedupe: str | None = None, status: str = "queued") -> int | None:
    return val("INSERT INTO jobs (kind, payload, dedupe, status) VALUES (%s, %s, %s, %s) ON CONFLICT (dedupe) "
               "DO NOTHING RETURNING id", kind, js(json.loads(json.dumps(payload or {}, default=str))), dedupe, status)


def requeue_dead() -> int:
    return len(q("UPDATE jobs SET status = 'queued', note = 'requeued: no heartbeat for 5 minutes' WHERE "
                 "status = 'running' AND heartbeat < %s RETURNING id", config.now() - DEAD_AFTER))


def claim() -> dict | None:
    """Start the oldest queued job, or None if one is already running (the database says no) or none waits."""
    requeue_dead()
    try:
        return one("UPDATE jobs SET status = 'running', started_at = %s, heartbeat = %s WHERE id = (SELECT id FROM "
                   "jobs WHERE status = 'queued' ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING *",
                   config.now(), config.now())
    except psycopg.errors.UniqueViolation:
        return None


def beat(job_id: int) -> None:
    q("UPDATE jobs SET heartbeat = %s WHERE id = %s AND status = 'running'", config.now(), job_id)


def finish(job_id: int, error: str | None = None, note: str | None = None) -> None:
    q("UPDATE jobs SET status = %s, error = %s, note = coalesce(%s, note), ended_at = now() WHERE id = %s",
      "failed" if error else "done", error, note, job_id)


def run_one() -> dict | None:
    job = claim()
    if not job:
        return None
    stop = threading.Event()

    def pulse():
        while not stop.wait(30):
            beat(job["id"])
    threading.Thread(target=pulse, daemon=True).start()
    try:
        res = HANDLERS[job["kind"]](job["payload"] or {})
        finish(job["id"], note=json.dumps(res, default=str)[:2000])
        return {"job": job["id"], "result": res}
    except Exception as e:      # a failing job must not kill the worker; the error is kept on the job row
        finish(job["id"], error=f"{type(e).__name__}: {e}"[:2000])
        traceback.print_exc()
        return {"job": job["id"], "error": str(e)}
    finally:
        stop.set()


def schedule_tick() -> list[int]:
    """Enqueue the no-model step once per hour while the schedule is on."""
    if not val("SELECT schedule_on FROM settings WHERE id = 1"):
        return []
    hour = config.now().astimezone(config.tz()).strftime("%Y-%m-%dT%H")
    return [j for j in [enqueue("observe", {}, dedupe=f"observe:{hour}")] if j]


def start_background() -> threading.Event:
    stop = threading.Event()

    def loop():
        while not stop.is_set():
            try:
                schedule_tick()
                while run_one():
                    pass
            except Exception:      # keep the worker alive across database hiccups
                traceback.print_exc()
            stop.wait(20)
    threading.Thread(target=loop, daemon=True, name="crm-worker").start()
    return stop


# ---- handlers --------------------------------------------------------------------------------------------------
@handler("observe")
def _observe(p):
    from .observe import observe_all
    return observe_all("schedule")


@handler("backfill")
def _backfill(p):
    from .observe import observe_all
    return observe_all("backfill", months=int(p.get("months") or 1))


@handler("organize")
def _organize(p):
    from .organize import run_in_app
    return run_in_app()


@handler("brief")
def _brief(p):
    from .brief import run_in_app
    return run_in_app()


@handler("work")
def _work(p):
    from .worker import run_items
    return run_items(p.get("ids") or [])


@handler("import")
def _import(p):
    from .importer import run_import
    from .records import Actor
    return run_import(p["files"], Actor("import", "import"), dry_run=False)
