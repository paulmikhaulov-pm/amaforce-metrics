"""Incremental ingest of Teamwork stage transitions into data/transitions.csv.

Each run:
  1. lists tasks of the project updated since the stored watermark;
  2. re-fetches the full audit history of each such task;
  3. replaces that task's rows in transitions.csv (idempotent, no duplicates);
  4. collects stage names seen in audits into data/stages.json;
  5. moves the watermark forward (with an overlap to be safe).

Environment:
  TW_SITE         e.g. https://yourcompany.teamwork.com   (required)
  TW_API_KEY      Teamwork API key of a read-only service user (required)
  TW_PROJECT_ID   default 390042
  TW_AUDIT_PATH   audit endpoint template, default below; verify with --selfcheck

Usage:
  python pipeline/ingest.py              # normal incremental run
  python pipeline/ingest.py --selfcheck  # verify API access and audit format on a known task
"""
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CSV = DATA / "transitions.csv"
STAGES = DATA / "stages.json"
STATE = DATA / "state.json"
TASKS = DATA / "tasks.csv"            # full task list snapshot: names, due dates, statuses
DAILY = DATA / "daily.csv"            # one row per day: open and overdue task counts
USERS = DATA / "users.json"           # Teamwork user id -> display name

SITE = os.environ.get("TW_SITE", "").rstrip("/")
KEY = os.environ.get("TW_API_KEY", "")
PROJECT_ID = int(os.environ.get("TW_PROJECT_ID") or "390042")
AUDIT_PATH = os.environ.get("TW_AUDIT_PATH") or "/projects/api/v3/tasks/{task_id}/audits.json"

COLUMNS = ["projectId", "taskId", "createdAt", "completedAt", "status",
           "date", "userId", "field", "before", "after"]
OVERLAP = timedelta(days=1)          # re-read the last day each run
MAX_FAILED_SHARE = 0.05              # abort if more than 5% of tasks fail to fetch
SELFCHECK_TASK = 17566560            # known task: 5 stage transitions, closed 2026-11-09


def get(path, params=None):
    url = SITE + path
    for attempt in range(5):
        r = requests.get(url, params=params, auth=(KEY, "x"), timeout=60)
        if r.status_code == 429:                       # rate limit: back off
            time.sleep(int(r.headers.get("Retry-After", 10)))
            continue
        if r.status_code >= 500 and attempt < 4:
            time.sleep(2 ** attempt)
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError(f"giving up on {url}")


def changed_tasks(since):
    """Tasks of the project updated after `since` (completed ones included)."""
    tasks, page = [], 1
    while True:
        js = get(f"/projects/api/v3/projects/{PROJECT_ID}/tasks.json", {
            "updatedAfter": since, "includeCompletedTasks": "true",
            "page": page, "pageSize": 250})
        tasks += js.get("tasks", [])
        if not js.get("meta", {}).get("page", {}).get("hasMore"):
            return tasks
        page += 1


def task_audits(task_id, users=None):
    """Full audit list of a task plus the stage names included in the response.

    User names found in the response are added to `users` when it is given."""
    audits, stages, page = [], {}, 1
    while True:
        js = get(AUDIT_PATH.format(task_id=task_id), {"page": page, "pageSize": 250})
        audits += js.get("audits", [])
        inc = js.get("included", {}) or {}
        for sid, st in (inc.get("stages") or {}).items():
            stages[str(sid)] = st.get("name")
        if users is not None:
            for uid, u in (inc.get("users") or {}).items():
                name = f"{u.get('firstName', '')} {u.get('lastName', '')}".strip()
                if name:
                    users[str(uid)] = name
        if not js.get("meta", {}).get("page", {}).get("hasMore"):
            return audits, stages
        page += 1


def snapshot_tasks(now):
    """Full task list of the project -> tasks.csv, plus today's open/overdue counts -> daily.csv.

    Failures here are not fatal: the previous snapshot is kept and the run goes on."""
    try:
        tasks, page = [], 1
        while True:
            js = get(f"/projects/api/v3/projects/{PROJECT_ID}/tasks.json", {
                "includeCompletedTasks": "true", "page": page, "pageSize": 250})
            tasks += js.get("tasks", [])
            if not js.get("meta", {}).get("page", {}).get("hasMore"):
                break
            page += 1
    except Exception as e:
        print(f"WARNING: task snapshot failed, keeping the previous one: {e}")
        return
    if not tasks:
        print("WARNING: task snapshot is empty, keeping the previous one")
        return
    t = pd.DataFrame([{k: x.get(k) for k in ("id", "name", "createdAt", "completedAt", "dueDate", "status")}
                      for x in tasks])
    t.to_csv(TASKS, index=False)

    today = now.strftime("%Y-%m-%d")
    open_ = t[t["status"] != "completed"]
    due = pd.to_datetime(open_["dueDate"], utc=True, errors="coerce")
    row = {"date": today, "open": int(len(open_)),
           "overdue": int((due < pd.Timestamp(today, tz="UTC")).sum())}
    daily = pd.read_csv(DAILY) if DAILY.exists() else pd.DataFrame(columns=list(row))
    daily = pd.concat([daily[daily["date"] != today], pd.DataFrame([row])]).sort_values("date")
    daily.to_csv(DAILY, index=False)
    print(f"task snapshot: {len(t)} tasks, {row['open']} open, {row['overdue']} overdue")


def to_rows(task, audits):
    """Keep only stageIDs changes, in the same shape as transitions.csv."""
    rows = []
    for a in audits:
        for ch in a.get("changes", []):
            if ch.get("field") != "stageIDs":
                continue
            rows.append({
                "projectId": PROJECT_ID, "taskId": task["id"],
                "createdAt": task.get("createdAt"), "completedAt": task.get("completedAt"),
                "status": task.get("status"), "date": a["date"], "userId": a.get("userId"),
                "field": "stageIDs",
                "before": ch.get("before") or None, "after": ch.get("after") or None})
    return rows


def selfcheck():
    audits, stages = task_audits(SELFCHECK_TASK)
    rows = to_rows({"id": SELFCHECK_TASK}, audits)
    got = [(str(r["date"]), r["before"], r["after"]) for r in sorted(rows, key=lambda r: r["date"])]
    print(f"{len(audits)} audits, {len(rows)} stage transitions, stages seen: {stages}")
    for g in got:
        print("  ", g)
    ok = any(a == 77746 and d.startswith("2026-11-09") for d, _, a in got) and len(got) >= 5
    print("SELFCHECK", "OK" if ok else "FAILED: audit path or response format differs, set TW_AUDIT_PATH")
    return 0 if ok else 1


def main():
    if not SITE or not KEY:
        print("TW_SITE / TW_API_KEY not set: skipping ingest, existing data is used as is.")
        return 0
    if "--selfcheck" in sys.argv:
        return selfcheck()

    state = json.loads(STATE.read_text())
    started = datetime.now(timezone.utc)
    since = state["updated_after"]
    old = pd.read_csv(CSV, dtype={"before": "Int64", "after": "Int64"})
    stage_names = json.loads(STAGES.read_text())
    users = json.loads(USERS.read_text()) if USERS.exists() else {}

    tasks = changed_tasks(since)
    print(f"{len(tasks)} tasks updated since {since}")

    known = set(old.taskId)
    new_rows, refreshed, failed = [], set(), []
    for t in tasks:
        try:
            audits, st = task_audits(t["id"], users)
        except Exception as e:                          # keep old rows for this task
            failed.append((t["id"], str(e)))
            continue
        rows = to_rows(t, audits)
        # A task we already know must not lose its history because of an empty response.
        if not rows and t["id"] in known:
            failed.append((t["id"], "empty audit response"))
            continue
        stage_names.update({k: v for k, v in st.items() if v})
        new_rows += rows
        refreshed.add(t["id"])

    if tasks and len(failed) / len(tasks) > MAX_FAILED_SHARE:
        print(f"ABORT: {len(failed)} of {len(tasks)} tasks failed, e.g. {failed[:3]}")
        return 1

    fresh = pd.DataFrame(new_rows, columns=COLUMNS).astype({"before": "Int64", "after": "Int64"})
    merged = pd.concat([old[~old.taskId.isin(refreshed)], fresh], ignore_index=True)
    merged = merged.drop_duplicates(["taskId", "date", "before", "after"]).sort_values(["taskId", "date"])

    # Sanity guard: history only grows; a big drop means a broken response, not real data.
    if len(merged) < len(old) * 0.99:
        print(f"ABORT: rows would drop from {len(old)} to {len(merged)}")
        return 1

    merged.to_csv(CSV, index=False)
    STAGES.write_text(json.dumps(stage_names, indent=2, ensure_ascii=False, sort_keys=True))
    USERS.write_text(json.dumps(users, indent=2, ensure_ascii=False, sort_keys=True))
    snapshot_tasks(started)
    state.update(updated_after=(started - OVERLAP).strftime("%Y-%m-%dT%H:%M:%SZ"),
                 last_run=started.strftime("%Y-%m-%dT%H:%M:%SZ"))
    STATE.write_text(json.dumps(state, indent=2))
    print(f"refreshed {len(refreshed)} tasks, {len(failed)} failed; rows {len(old)} -> {len(merged)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
