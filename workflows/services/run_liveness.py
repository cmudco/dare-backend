"""Which workflow runs some web process is executing right now."""

from core.services.liveness import Liveness

LIVE_RUNS = Liveness("workflow_run", heartbeat_seconds=20, live_seconds=90)
