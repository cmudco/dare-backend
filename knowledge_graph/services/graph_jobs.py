"""Whether the job of a graph is still on its way, and what to do when it is not."""

import logging
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from django_rq import get_connection
from rq.exceptions import NoSuchJobError
from rq.job import Job, JobStatus

from knowledge_graph.constants import GraphStatus
from knowledge_graph.models import KnowledgeGraph
from knowledge_graph.services.relation_service import RelationBuildService

logger = logging.getLogger(__name__)

BUSY_STATUSES = (
    GraphStatus.PREPARING,
    GraphStatus.DISCOVERING,
    GraphStatus.BUILDING,
    GraphStatus.CHECKING_NAMES,
)
_ALIVE = (
    JobStatus.QUEUED,
    JobStatus.STARTED,
    JobStatus.DEFERRED,
    JobStatus.SCHEDULED,
)
# A graph is saved a moment before its job is queued.
HANDOVER = timedelta(minutes=2)
INTERRUPTED_ERROR = "This stopped because the server restarted. Start it again."


def job_is_alive(graph: KnowledgeGraph) -> bool:
    """A worker that dies mid-job leaves the status behind; the queue knows better."""
    try:
        job = Job.fetch(graph.job_id, connection=get_connection("default"))
    except NoSuchJobError:
        return False
    return job.get_status() in _ALIVE


def close_interrupted_graphs() -> int:
    """Say of every graph whose job is gone that it stopped; returns how many."""
    busy = KnowledgeGraph.objects.filter(
        status__in=BUSY_STATUSES, updated_at__lt=timezone.now() - HANDOVER
    )
    closed = 0
    for found in busy:
        if job_is_alive(found):
            continue
        with transaction.atomic():
            # Its job may have ended, or a new one begun, since it was looked up.
            unchanged = busy.select_for_update().filter(
                pk=found.pk, job_id=found.job_id
            )
            if unchanged.first():
                logger.warning("Graph %s lost its job", found.pk)
                RelationBuildService.mark_failed(found.pk, INTERRUPTED_ERROR)
                closed += 1
    return closed
