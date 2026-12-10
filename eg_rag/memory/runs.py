"""Atomic run snapshots for debugging and later human review."""

import json
import os
import time
from datetime import datetime, timezone
from uuid import uuid4


class RunLog:
    def __init__(self, directory, question, monitor_path=None):
        self.id = uuid4().hex
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / (self.id + ".json")
        if monitor_path:
            from ..monitoring.runs import Monitor
            self.monitor = Monitor(monitor_path)
        else:
            self.monitor = None
        self.data = {"schema_version": 1, "run_id": self.id, "status": "running",
                     "review_status": "unreviewed", "question": question, "events": []}
        self.record("started")

    def record(self, kind, **details):
        self.data["events"].append({"kind": kind, "time": datetime.now(timezone.utc).isoformat(), **details})
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        for attempt in range(5):
            try:
                os.replace(temporary, self.path)
                break
            except PermissionError as error:
                if getattr(error, "winerror", None) not in (5, 32) or attempt == 4:
                    raise
                time.sleep(0.025 * 2**attempt)
        if self.monitor:
            self.monitor.record_run(self.data)

    def finish(self, status, **details):
        self.data["status"] = status
        self.record(status, **details)
