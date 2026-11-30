"""Compute every dashboard metric from data/ into site/data.json.

Single source of truth for definitions (see DEFINITIONS in the page footer).
Every metric is pinned by tests/test_metrics.py on the frozen seed export, so a
definition cannot change silently.

Inputs
  data/transitions.csv  stage transitions (always)
  data/tasks.csv        task list snapshot: arrivals, bugs        (optional)
  data/daily.csv        daily open/overdue counts                 (optional)
  data/capacity.csv     person-days per month from PeopleForce    (optional)
  data/history.json     published values for months before automation
  data/people.json      display names and roles
  data/users.json       Teamwork names collected by ingest
"""
import json
import math
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
OUT = ROOT / "site" / "data.json"

# Stage IDs of the A4C workflow (Teamwork workflow 17950)
RFD, SB, DEV, RQA, BLK, CR, RQ, QA, TOV, RFR, REL, CL, ARC = (
    77738, 87623, 77739, 77741, 78650, 77740, 83155, 77742, 77743, 77744, 77745, 77746, 86143)
STAGE_KEYS = {RFD: "Ready for Development", SB: "Sprint Backlog", DEV: "In Development",
              RQA: "Returned from QA", BLK: "Blocked", CR: "Code Review", RQ: "Ready for QA",
              QA: "QA Testing", TOV: "Task Owner Validation", RFR: "Ready for Release", REL: "Released"}
DELIVERY_PATH = {QA, RFR, REL}
REVIEW_BACK = {DEV, RFD, SB, RQA}          # "returned from review" = Code Review -> one of these

FIRST_MONTH = os.environ.get("METRICS_FIRST_MONTH", "2026-07")
MAX_MONTHS = 6                               # months shown on the page
MIN_SAMPLE = 10                              # below this, per-person values are greyed out
DEV_THRESHOLD = 10                           # review handoffs in the window to appear as a developer
QA_THRESHOLD = 10                            # QA decisions in the window to appear as a tester


# ---------- helpers ----------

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
    """Nearest-rank 90th percentile, element at round(0.9 * (n - 1))."""
    s = sorted(values)
    return s[int(round(0.9 * (len(s) - 1)))] if s else None


def r1(x):
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else round(float(x), 1)


def med(v):
    return r1(np.median(v)) if len(v) else None


def mean(v):
    return r1(np.mean(v)) if len(v) else None


def pct(a, b):
    return round(100 * a / b) if b else None


def month_bounds(m):
    s = pd.Timestamp(m + "-01", tz="UTC")
    return s, s + pd.offsets.MonthBegin(1)


def read_json(path, default):
    return json.loads(path.read_text()) if path.exists() else default


# ---------- loading ----------

def load(csv=None):
    csv = Path(csv or os.environ.get("METRICS_CSV") or DATA / "transitions.csv")
    d = pd.read_csv(csv, parse_dates=["date", "createdAt", "completedAt"],
                    dtype={"before": "Int64", "after": "Int64"})
    d = d.sort_values(["taskId", "date"]).reset_index(drop=True)
    d["m"] = d["date"].dt.strftime("%Y-%m")
    return d


def passages(d, end):
    """One row per stay in a stage: task, stage, start, end (next transition or `end`)."""
    nxt = d.groupby("taskId")["date"].shift(-1)
    p = pd.DataFrame({"taskId": d["taskId"], "stage": d["after"], "userId": d["userId"],
                      "start": d["date"], "end": nxt.fillna(end), "open": nxt.isna()})
    return p.dropna(subset=["stage"])


# ---------- metrics ----------

class Metrics:
    def __init__(self, d, now=None):
        self.d = d
        self.until = d["date"].max()
        self.now = now or self.until
        last = d.groupby("taskId").tail(1)
        closed = last[last["after"] == CL].copy()
        passed = set(d.loc[d["after"].isin(DELIVERY_PATH) | d["before"].isin(DELIVERY_PATH), "taskId"])
        closed["delivered"] = closed["taskId"].isin(passed)
        closed["mc"] = closed["date"].dt.strftime("%Y-%m")
        closed["lead"] = [workdays(c, x) for c, x in zip(closed["createdAt"], closed["date"])]
        dev = d[d["after"] == DEV].sort_values("date")
        self.first_dev = dev.groupby("taskId").head(1).set_index("taskId")
        fd = closed["taskId"].map(self.first_dev["date"])
        closed["cycle"] = [workdays(a, b) if pd.notna(a) else np.nan for a, b in zip(fd, closed["date"])]
        self.closed = closed
        self.delivered_ids = set(closed.loc[closed["delivered"], "taskId"])
        self.last_stage = last.set_index("taskId")["after"]
        self.status = d.groupby("taskId")["status"].last()
        self.completed_at = d.groupby("taskId")["completedAt"].first()
        P = passages(d, self.until)
        # Time after completion is not work in a stage (a closed task can sit in "Released" forever).
        done = P["taskId"].map(self.completed_at)
        clip = done.notna() & (done < P["end"])
        P.loc[clip, "end"] = done[clip]
        P.loc[clip, "open"] = False
        self.P = P[P["end"] > P["start"]]

        all_months = pd.period_range(FIRST_MONTH, self.until.strftime("%Y-%m"), freq="M").astype(str).tolist()
        self.months = all_months[-MAX_MONTHS:]
        self.partial = self.months[-1] == self.until.strftime("%Y-%m")   # current month is never complete

    def window(self, m):
        s, e = month_bounds(m)
        return s, min(e, self.until)

    def workdays_in(self, m):
        s, e = month_bounds(m)
        if self.until < e:
            e = self.until.normalize() + pd.Timedelta(days=1)
        return int(np.busday_count(s.date(), e.date()))

    # --- flow ---
    def flow(self):
        out = {k: [] for k in ("delivered", "admin", "deliveredPerDay", "workdays")}
        lead = {"med": [], "avg": [], "p90": []}
        cyc = {"med": [], "avg": [], "p90": [], "n": []}
        for m in self.months:
            cm = self.closed[self.closed["mc"] == m]
            dl = cm[cm["delivered"]]
            wd = self.workdays_in(m)
            out["delivered"].append(int(len(dl)))
            out["admin"].append(int((~cm["delivered"]).sum()))
            out["workdays"].append(wd)
            out["deliveredPerDay"].append(round(len(dl) / wd, 2) if wd else None)
            lead["med"].append(med(dl["lead"])); lead["avg"].append(mean(dl["lead"]))
            lead["p90"].append(r1(p90(dl["lead"])))
            c = dl["cycle"].dropna()
            cyc["med"].append(med(c)); cyc["avg"].append(mean(c))
            cyc["p90"].append(r1(p90(c))); cyc["n"].append(int(len(c)))
        out["lead"], out["cycle"] = lead, cyc
        return out

    # --- returns ---
    def returns(self, delivered):
        d = self.d
        qa = d[d["after"] == RQA]
        rv = d[(d["before"] == CR) & d["after"].isin(REVIEW_BACK)]
        qa_n = [int(qa.loc[qa["m"] == m, "taskId"].nunique()) for m in self.months]
        rv_n = [int(rv.loc[rv["m"] == m, "taskId"].nunique()) for m in self.months]
        return {"qaTasks": qa_n, "reviewTasks": rv_n,
                "qaPct": [pct(a, b) for a, b in zip(qa_n, delivered)],
                "reviewPct": [pct(a, b) for a, b in zip(rv_n, delivered)]}

    # --- stage times ---
    def stages(self):
        P = self.P[self.P["stage"].isin(STAGE_KEYS)]
        res = {name: {"avg": [], "med": [], "n": []} for name in STAGE_KEYS.values()}
        for m in self.months:
            s, e = self.window(m)
            q = P[(P["start"] < e) & (P["end"] > s)]
            w = pd.Series([workdays(a, b) for a, b in zip(q["start"].clip(lower=s), q["end"].clip(upper=e))],
                          index=q.index, dtype=float)
            for sid, name in STAGE_KEYS.items():
                v = w[q["stage"] == sid]
                res[name]["avg"].append(mean(v) if len(v) else None)
                res[name]["med"].append(med(v) if len(v) else None)
                res[name]["n"].append(int(len(v)))
        return res

    # --- board (CFD) ---
    def board_at(self, t):
        """Open work per stage at moment t: not completed by t, not in Closed/Archive."""
        P = self.P
        q = P[(P["start"] <= t) & (P["end"] > t) | ((P["start"] <= t) & P["open"])]
        done = q["taskId"].map(self.completed_at)
        q = q[~(done.notna() & (done <= t)) & q["stage"].isin(STAGE_KEYS)]
        return q["stage"].value_counts()

    def cfd(self):
        s = month_bounds(self.months[0])[0]
        days = pd.bdate_range(s.tz_convert(None).normalize(), self.until.tz_convert(None).normalize())
        dl = self.closed[self.closed["delivered"] & (self.closed["date"] >= s)]["date"].sort_values()
        out = {"labels": [], "done": [], "series": {name: [] for name in STAGE_KEYS.values()}}
        for day in days:
            t = min(pd.Timestamp(day, tz="UTC") + pd.Timedelta(hours=23, minutes=59, seconds=59), self.until)
            out["labels"].append(day.strftime("%d.%m"))
            out["done"].append(int((dl <= t).sum()))
            b = self.board_at(t)
            for sid, name in STAGE_KEYS.items():
                out["series"][name].append(int(b.get(sid, 0)))
        return out

    def wip_end(self):
        return [int(self.board_at(self.window(m)[1]).sum()) for m in self.months]

    # --- rework pickup ---
    def rework(self):
        x = self.P[self.P["stage"] == RQA].copy()
        ca = x["taskId"].map(self.completed_at)
        x["e"] = np.where(x["open"], ca, x["end"])
        x["e"] = pd.to_datetime(x["e"], utc=True)
        x = x[x["e"].notna() & (x["e"] > x["start"])]
        x["w"] = [workdays(a, b) for a, b in zip(x["start"], x["e"])]
        x["m"] = x["start"].dt.strftime("%Y-%m")
        g = [x[x["m"] == m]["w"] for m in self.months]
        return {"med": [med(v) for v in g], "avg": [mean(v) for v in g], "n": [int(len(v)) for v in g]}

    # --- taken into development and how much reached production ---
    def cohort(self, user=None):
        fd = self.first_dev if user is None else self.first_dev[self.first_dev["userId"] == user]
        fdm = fd["date"].dt.strftime("%Y-%m")
        still_open = set(self.last_stage[self.last_stage != CL].index) & \
            set(self.status[self.status != "completed"].index)
        tot, rel, op = [], [], []
        for m in self.months:
            T = set(fdm[fdm == m].index)
            tot.append(len(T))
            rel.append(pct(len(T & self.delivered_ids), len(T)))
            op.append(pct(len(T & still_open), len(T)))
        return {"taken": tot, "reachedPct": rel, "openPct": op}

    # --- people ---
    def dev(self, uid):
        d = self.d
        nxt = d.groupby("taskId")["after"].shift(-1)
        h = d[(d["after"] == CR) & (d["userId"] == uid)]
        hn = nxt[h.index]
        handoffs, reviewed, back = [], [], []
        for m in self.months:
            sel = h["m"] == m
            done = sel & hn.notna()
            handoffs.append(int(sel.sum()))
            reviewed.append(int(done.sum()))
            back.append(int((done & hn.isin(REVIEW_BACK)).sum()))
        co = self.cohort(uid)
        fd = self.first_dev[self.first_dev["userId"] == uid]["date"]
        lt, ltn = [], []
        for m in self.months:
            z = self.closed[self.closed["delivered"] & (self.closed["mc"] == m) & self.closed["taskId"].isin(fd.index)]
            w = [workdays(fd[t], c) for t, c in zip(z["taskId"], z["date"])]
            lt.append(med(w) if w else None); ltn.append(len(w))
        return {"handoffs": handoffs, "reviewed": reviewed, "reviewBack": back,
                "reviewBackPct": [pct(b, r) for b, r in zip(back, reviewed)],
                "taken": co["taken"], "reachedPct": co["reachedPct"], "lead": lt, "leadN": ltn}

    def qa(self, uid):
        q = self.d[(self.d["before"] == QA) & (self.d["userId"] == uid)]
        return {"checks": [int((q["m"] == m).sum()) for m in self.months],
                "back": [int(((q["m"] == m) & (q["after"] == RQA)).sum()) for m in self.months]}

    def people(self, roster, names):
        d = self.d[self.d["m"].isin(self.months)]
        ignore = {int(k) for k, v in roster.items() if v.get("role") == "ignore"}
        h = d[d["after"] == CR]["userId"].value_counts()
        q = d[d["before"] == QA]["userId"].value_counts()
        recent = d[d["m"].isin(self.months[-2:])]
        active = set(recent["userId"])                      # left the team -> drops off the page
        dev_ids = [u for u, c in h.items() if c >= DEV_THRESHOLD and u not in ignore and u in active
                   and roster.get(str(u), {}).get("role", "dev") == "dev"]
        qa_ids = [u for u, c in q.items() if c >= QA_THRESHOLD and u not in ignore and u in active
                  and roster.get(str(u), {}).get("role", "qa") == "qa"]

        def name(u):
            return roster.get(str(u), {}).get("name") or names.get(str(u)) or f"User {u}"

        devs = [{"id": int(u), "name": name(u), **self.dev(u)} for u in dev_ids]
        qas = [{"id": int(u), "name": name(u), **self.qa(u)} for u in qa_ids]
        devs.sort(key=lambda x: -sum(x["handoffs"]))
        qas.sort(key=lambda x: -sum(x["checks"]))
        return devs, qas


# ---------- external inputs (task list, daily snapshot, capacity) ----------

def task_list_metrics(months, history):
    arrived, opened, closed_b, overdue = [], [], [], []
    tasks = DATA / "tasks.csv"
    t = pd.read_csv(tasks, parse_dates=["createdAt", "completedAt"]) if tasks.exists() else None
    daily = pd.read_csv(DATA / "daily.csv") if (DATA / "daily.csv").exists() else None
    for m in months:
        if m in history.get("arrived", {}):
            arrived.append(history["arrived"][m]); overdue.append(history["overdue"].get(m))
            opened.append(history["bugs_opened"].get(m)); closed_b.append(history["bugs_closed"].get(m))
            continue
        if t is not None:
            bug = t["name"].fillna("").str.contains("bug", case=False)
            arrived.append(int((t["createdAt"].dt.strftime("%Y-%m") == m).sum()))
            opened.append(int((bug & (t["createdAt"].dt.strftime("%Y-%m") == m)).sum()))
            closed_b.append(int((bug & (t["completedAt"].dt.strftime("%Y-%m") == m)).sum()))
        else:
            arrived.append(None); opened.append(None); closed_b.append(None)
        if daily is not None and (daily["date"].str[:7] == m).any():
            overdue.append(int(daily[daily["date"].str[:7] == m].iloc[-1]["overdue"]))
        else:
            overdue.append(None)
    return {"arrived": arrived, "overdue": overdue, "bugsOpened": opened, "bugsClosed": closed_b}


def capacity(months, delivered, history):
    cap = pd.read_csv(DATA / "capacity.csv") if (DATA / "capacity.csv").exists() else pd.DataFrame()
    devs, days = [], []
    for m in months:
        row = cap[cap["month"] == m] if len(cap) else cap
        if len(row):
            devs.append(int(row.iloc[-1]["devs"])); days.append(r1(row.iloc[-1]["person_days"]))
        else:
            devs.append(history.get("capacity_devs", {}).get(m))
            days.append(history.get("capacity_days", {}).get(m))
    return {"devs": devs, "personDays": days,
            "perDev": [r1(x / n) if x and n else None for x, n in zip(days, devs)],
            "perHead": [r1(t / n) if n else None for t, n in zip(delivered, devs)],
            "perPersonDay": [round(t / x, 2) if x else None for t, x in zip(delivered, days)]}


# ---------- assemble ----------

def compute(csv=None):
    d = load(csv)
    M = Metrics(d)
    roster = {k: v for k, v in read_json(DATA / "people.json", {}).items() if isinstance(v, dict)}
    names = read_json(DATA / "users.json", {})
    history = read_json(DATA / "history.json", {})

    flow = M.flow()
    ext = task_list_metrics(M.months, history)
    wd = flow["workdays"]
    devs, qas = M.people(roster, names)
    return {
        "generatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dataUntil": M.until.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "months": M.months,
        "partialLast": bool(M.partial),
        "tasks": int(d["taskId"].nunique()),
        "transitions": int(len(d)),
        "team": {
            **flow,
            **ext,
            "arrivedPerDay": [round(a / w, 2) if a is not None and w else None for a, w in zip(ext["arrived"], wd)],
            "backlogGrowth": [a - t if a is not None else None for a, t in zip(ext["arrived"], flow["delivered"])],
            "wipEnd": M.wip_end(),
            **M.returns(flow["delivered"]),
            "stages": M.stages(),
            "cfd": M.cfd(),
            "rework": M.rework(),
            "cohort": M.cohort(),
            "capacity": capacity(M.months, flow["delivered"], history),
        },
        "people": {"devs": devs, "qa": qas, "minSample": MIN_SAMPLE},
    }


if __name__ == "__main__":
    OUT.parent.mkdir(exist_ok=True)
    data = compute(sys.argv[1] if len(sys.argv) > 1 else None)
    OUT.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    t = data["team"]
    print(json.dumps({"months": data["months"], "delivered": t["delivered"], "wipEnd": t["wipEnd"]}))
