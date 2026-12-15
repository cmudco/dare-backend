from django.core.management import call_command
from django.utils import timezone
from django_rq import get_scheduler

# Every refresh records the token it issues and blacklists the one it used, so
# these rows grow with use; expired ones prove nothing and are deleted daily.
FLUSH_INTERVAL_SECONDS = 24 * 60 * 60


def flush_expired_tokens_job() -> None:
    call_command("flushexpiredtokens")


class ExpiredTokenFlushScheduler:
    """Registered by every worker at startup; the fixed job id keeps it to one."""

    def __init__(self, queue_name: str = "default"):
        self.scheduler = get_scheduler(queue_name)
        self.job_id = "flush_expired_tokens"

    def start(self) -> dict:
        self.scheduler.cancel(self.job_id)
        self.scheduler.schedule(
            scheduled_time=timezone.now(),
            func=flush_expired_tokens_job,
            interval=FLUSH_INTERVAL_SECONDS,
            repeat=None,
            id=self.job_id,
            description="Delete expired JWT records",
        )
        return {"status": "started", "job_id": self.job_id}
