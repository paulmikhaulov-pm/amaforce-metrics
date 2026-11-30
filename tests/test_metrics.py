"""Metric definitions are frozen: the seed export must always give the same numbers.

* test_matches_published_dashboard: values that reproduce the October 2026
  dashboard exactly (the ones its footer lists as verified, plus the
  individual tab).
* test_snapshot: every other number on the page, pinned to tests/pinned_seed.json.
  After a deliberate change of a definition run `python tests/pin.py`
  and commit the new snapshot together with the change.
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "pipeline"))
sys.path.insert(0, str(HERE))
import metrics  # noqa: E402
from seed import fingerprints, pinned_view, seed_csv  # noqa: E402

DATA = metrics.compute(seed_csv())
T = DATA["team"]
DEV = {p["name"]: p for p in DATA["people"]["devs"]}
QA = {p["name"]: p for p in DATA["people"]["qa"]}


def first4(x):
    return x[:4]


def test_matches_published_dashboard():
    assert first4(T["delivered"]) == [195, 94, 104, 125]
    assert first4(T["admin"]) == [240, 35, 24, 53]
    assert first4(T["deliveredPerDay"]) == [8.48, 4.48, 4.73, 5.68]
    assert first4(T["lead"]["med"]) == [13.0, 9.6, 11.0, 15.5]
    assert first4(T["lead"]["avg"]) == [56.8, 29.7, 21.5, 35.8]
    assert first4(T["lead"]["p90"]) == [212.8, 106.1, 44.8, 73.2]
    assert first4(T["cycle"]["med"]) == [8.8, 6.2, 8.0, 7.2]
    assert first4(T["cycle"]["avg"]) == [16.2, 15.2, 15.7, 12.9]
    assert first4(T["cycle"]["p90"]) == [38.8, 39.5, 34.2, 35.0]
    assert first4(T["cycle"]["n"]) == [133, 77, 89, 102]
    assert first4(T["qaTasks"]) == [35, 32, 34, 36]
    assert first4(T["reviewTasks"]) == [8, 21, 26, 9]
    assert first4(T["qaPct"]) == [18, 34, 33, 29]
    assert first4(T["reviewPct"]) == [4, 22, 25, 7]
    assert first4(T["rework"]["med"]) == [0.8, 0.1, 0.2, 0.1]
    assert first4(T["rework"]["avg"]) == [2.7, 2.1, 0.8, 0.9]
    assert first4(T["rework"]["n"]) == [44, 40, 42, 39]
    assert first4(T["cohort"]["taken"]) == [130, 117, 110, 139]
    assert first4(T["cohort"]["reachedPct"]) == [71, 64, 79, 53]

    published = {
        "Illia S":      ([11, 65, 80, 38], [80, 71, 72, 67], [10, 35, 36, 33], [None, 10.0, 13.2, 8.8], [27, 32, 44, 3], [11, 63, 80, 33]),
        "Mykhailo D":   ([30, 24, 14, 19], [86, 85, 92, 58], [28, 20, 12, 19], [4.9, 4.9, 7.0, 6.9], [0, 0, 0, 5], [30, 24, 14, 19]),
        "Oleksandr M":  ([24, 17, 19, 15], [64, 59, 100, 62], [14, 17, 14, 13], [6.9, 1.9, 7.9, 5.4], [0, 0, 5, 8], [24, 12, 19, 13]),
        "Dmytro H":     ([23, 14, 12, 29], [44, 14, 83, 40], [16, 7, 12, 25], [5.9, 26.7, 9.0, 7.1], [0, 31, 0, 17], [22, 13, 12, 29]),
        "Viktoriia Sh": ([17, 12, 15, 17], [57, 64, 85, 61], [14, 11, 13, 18], [5.8, 5.9, 6.8, 7.5], [6, 0, 0, 6], [17, 12, 15, 17]),
        "Anatolii L":   ([7, 8, 11, 14], [100, 85, 73, 64], [5, 13, 15, 14], [7.4, 5.3, 5.4, 6.7], [14, 29, 9, 0], [7, 7, 11, 13]),
    }
    for name, (h, fin, fn, lt, p, rn) in published.items():
        d = DEV[name]
        assert first4(d["handoffs"]) == h, name
        assert first4(d["reachedPct"]) == fin, name
        assert first4(d["taken"]) == fn, name
        assert first4(d["lead"]) == lt, name
        assert first4(d["reviewBackPct"]) == p, name
        assert first4(d["reviewed"]) == rn, name

    qa = {"Yurii QA": ([47, 34, 37, 45], [9, 11, 10, 7]), "Arthur Horban": ([50, 31, 45, 37], [5, 7, 8, 4]),
          "Nvard QA": ([25, 34, 31, 7], [7, 9, 5, 2]), "Vitalii QA": ([18, 11, 17, 51], [3, 2, 4, 16]),
          "Mitchell PSP": ([0, 0, 0, 20], [0, 0, 0, 8])}
    for name, (t, b) in qa.items():
        assert first4(QA[name]["checks"]) == t, name
        assert first4(QA[name]["back"]) == b, name


def test_snapshot():
    pinned = json.loads((HERE / "pinned_seed.json").read_text())
    got = fingerprints(json.loads(json.dumps(pinned_view(DATA))))
    changed = [k for k in pinned if got.get(k) != pinned[k]]
    assert not changed, f"changed: {changed}; if intended, run python tests/pin.py"
