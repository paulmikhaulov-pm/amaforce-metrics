"""Regression tests: July-October 2026 must reproduce the published dashboard.

These months are closed history; if a test fails after a change, the definition
changed, not the data. Fix the code or consciously update the pinned values.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))
import metrics  # noqa: E402

PINNED = {
    "2026-07": {"delivered": 195, "admin": 240, "lead_med": 13.0, "lead_mean": 56.8, "p90": 212.8},
    "2026-08": {"delivered": 94, "admin": 35, "lead_med": 9.6, "lead_mean": 29.7, "p90": 106.1},
    "2026-09": {"delivered": 104, "admin": 24, "lead_med": 11.0, "lead_mean": 21.5, "p90": 44.8},
    "2026-10": {"delivered": 125, "admin": 53, "lead_med": 15.5, "lead_mean": 35.8, "p90": 73.2},
}

DATA = metrics.compute()


def at(key, month, sub=None):
    i = DATA["months"].index(month)
    return DATA[key][sub][i] if sub else DATA[key][i]


def test_delivered_and_admin():
    for m, v in PINNED.items():
        assert at("delivered", m) == v["delivered"], m
        assert at("admin_closed", m) == v["admin"], m


def test_lead_time():
    for m, v in PINNED.items():
        assert at("lead", m, "median") == v["lead_med"], m
        assert at("lead", m, "mean") == v["lead_mean"], m
        assert at("lead", m, "p90") == v["p90"], m
