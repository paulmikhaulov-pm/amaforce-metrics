"""Compute dashboard metrics from data/transitions.csv into site/data.json.

Definitions follow the footer of the current dashboard. Every metric added here
must get a regression test in tests/ that pins July-October 2026 to the
published values, so definitions cannot silently drift.

Implemented now (the pipeline core): delivered, administrative closures,
lead time (median / mean / p90). The remaining dashboard metrics are ported
here one by one in the next step.
"""
import json
import math
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
CSV = ROOT / "data" / "transitions.csv"
OUT = ROOT / "site" / "data.json"

CLOSED = 77746
DELIVERY_PATH = {77742, 77744, 77745}   # QA Testing, Ready for Release, Released
FIRST_MONTH = "2026-07"


def load():
    d = pd.read_csv(CSV, parse_dates=["date", "createdAt"], dtype={"before": "Int64", "after": "Int64"})
    return d.sort_values(["taskId", "date"])


def workdays(a, b):
    """Fractional Mon-Fri days between two UTC timestamps (holidays not excluded)."""
    a, b = a.tz_convert(None), b.tz_convert(None)
    if b <= a:
        return 0.0
    da, db = a.normalize(), b.normalize()

    def part(day, start, end):
        return 0.0 if day.weekday() >= 5 else (end - start).total_seconds() / 86400

    if da == db:
        return part(da, a, b)
    full = np.busday_count((da + pd.Timedelta(days=1)).date(), db.date())
    return full + part(da, a, da + pd.Timedelta(days=1)) + part(db, db, b)


def p90(values):
    """Nearest-rank 90th percentile."""
    s = sorted(values)
    return s[max(0, math.ceil(0.9 * len(s)) - 1)] if s else None


def closures(d):
    """Final transition into Closed per task, split into delivered / administrative."""
    last = d.groupby("taskId").tail(1)
    closed = last[last["after"] == CLOSED].copy()
    passed = set(d.loc[d["after"].isin(DELIVERY_PATH) | d["before"].isin(DELIVERY_PATH), "taskId"])
    closed["delivered"] = closed["taskId"].isin(passed)
    closed["month"] = closed["date"].dt.strftime("%Y-%m")
    closed["lead"] = [workdays(c, x) for c, x in zip(closed["createdAt"], closed["date"])]
    return closed


def compute():
    d = load()
    cl = closures(d)
    cl = cl[cl["month"] >= FIRST_MONTH]
    months = sorted(cl["month"].unique())
    out = {"generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "data_until": d["date"].max().strftime("%Y-%m-%dT%H:%M:%SZ"),
           "months": months, "delivered": [], "admin_closed": [],
           "lead": {"median": [], "mean": [], "p90": []}}
    for m in months:
        cm = cl[cl["month"] == m]
        dl = cm[cm["delivered"]]
        out["delivered"].append(int(len(dl)))
        out["admin_closed"].append(int((~cm["delivered"]).sum()))
        out["lead"]["median"].append(round(float(dl["lead"].median()), 1) if len(dl) else None)
        out["lead"]["mean"].append(round(float(dl["lead"].mean()), 1) if len(dl) else None)
        out["lead"]["p90"].append(round(float(p90(dl["lead"])), 1) if len(dl) else None)
    return out


if __name__ == "__main__":
    OUT.parent.mkdir(exist_ok=True)
    data = compute()
    OUT.write_text(json.dumps(data, indent=1, ensure_ascii=False))
    print(json.dumps({k: data[k] for k in ("months", "delivered", "admin_closed")}))
