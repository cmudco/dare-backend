from django.utils import timezone
from django_rq import get_scheduler

from workflows.services.interrupted_runs import close_interrupted_runs

SWEEP_INTERVAL_SECONDS = 5 * 60


def close_interrupted_runs_job() -> int:
    return close_interrupted_runs()


class InterruptedRunScheduler:
    """Registered by every worker at startup; the fixed job id keeps it to one."""

    def __init__(self, queue_name: str = "default"):
        self.scheduler = get_scheduler(queue_name)
        self.job_id = "close_interrupted_workflow_runs"

    def start(self) -> dict:
        self.scheduler.cancel(self.job_id)
        self.scheduler.schedule(
            scheduled_time=timezone.now(),
            func=close_interrupted_runs_job,
            interval=SWEEP_INTERVAL_SECONDS,
            repeat=None,
            id=self.job_id,
            description="Close workflow runs that a restart cut off",
        )
        return {"status": "started", "job_id": self.job_id}
