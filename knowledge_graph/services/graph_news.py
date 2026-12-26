"""Tells a user when a graph has finished, failed or needs their go-ahead."""

from django.utils.translation import gettext as _

from knowledge_graph.constants import GraphStatus
from knowledge_graph.models import KnowledgeGraph
from notifications.constants import NotificationCategory
from notifications.services import notify, notify_problem


def announce_graph(graph: KnowledgeGraph) -> None:
    """``graph`` has just come to rest in its current status."""
    path = f"/knowledge-graphs/{graph.pk}"
    if graph.status == GraphStatus.FAILED:
        title = _("Your graph “{name}” stopped").format(name=graph.name)
        notify_problem(graph.user_id, title, path=path)
        return
    if graph.status == GraphStatus.AWAITING_APPROVAL:
        title = _("Your graph “{name}” is waiting for you")
        message = _("Check the cost and approve it to read the relationships.")
        category = NotificationCategory.INFO
    else:
        title = _("Your graph “{name}” is ready")
        message = (
            _("Its relationships are read. Try a question about how things connect.")
            if graph.status == GraphStatus.READY
            else _("Its names are matched, so chats can use it now.")
        )
        category = NotificationCategory.SUCCESS
    notify(
        graph.user_id,
        title=title.format(name=graph.name),
        message=message,
        category=category,
        path=path,
    )
