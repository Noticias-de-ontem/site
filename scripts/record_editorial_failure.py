"""Record an infrastructure failure without altering the review queue."""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

root = Path(__file__).resolve().parents[1]
day, phase = sys.argv[1:3]
from datetime import date
date.fromisoformat(day)
path = root / "editorial_runs" / (day + ".json")
if path.exists() and json.loads(path.read_text(encoding="utf-8")).get("status") == "ready":
    sys.exit(0)
path.parent.mkdir(parents=True, exist_ok=True)
path.write_text(json.dumps({
    "date": day, "version": 1, "status": "recovery_pending", "error": phase,
    "retry_after": (datetime.now(timezone.utc) + timedelta(hours=12)).isoformat(),
}, indent=2) + "\n", encoding="utf-8")
