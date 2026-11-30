"""Regenerate tests/pinned_seed.json after a deliberate change of a metric definition."""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "pipeline"))
sys.path.insert(0, str(HERE))
import metrics  # noqa: E402
from seed import fingerprints, pinned_view, seed_csv  # noqa: E402

view = json.loads(json.dumps(pinned_view(metrics.compute(seed_csv()))))
fp = fingerprints(view)
(HERE / "pinned_seed.json").write_text(json.dumps(fp, indent=1) + "\n")
print(json.dumps(fp, indent=1))
