"""Recheck the merged queue before pushing a completed edition."""
import json
import sys
from datetime import date
from pathlib import Path

from audit_editorial_day import audit_day
from generate_editorial_day import write_json

root = Path(__file__).resolve().parents[1]
day = date.fromisoformat(sys.argv[1])
posts = json.loads((root / "pending_posts.json").read_text(encoding="utf-8"))
report = audit_day(posts, day, project_root=root)
if not report["complete"]:
    raise SystemExit("A fila resultante da sincronização não passou a auditoria.")
path = root / "editorial_runs" / (str(day) + ".json")
state = json.loads(path.read_text(encoding="utf-8"))
state["audit"] = report
write_json(path, state)
