"""Tells a user when a graph has finished, failed or needs their go-ahead."""

from django.utils.translation import gettext as _

from knowledge_graph.constants import GraphStatus
from knowledge_graph.models import KnowledgeGraph
from notifications.constants import NotificationCategory
from notifications.services import notify, notify_problem, occurrence, settle


def _name(graph_id: int) -> str:
    return f"graph:{graph_id}"


def graph_moves_on(user_id: int, graph_id: int) -> None:
    """Work on it starts again or it is deleted, so what it last asked or said is
    over."""
    settle(user_id, _name(graph_id))


def announce_graph(graph: KnowledgeGraph) -> None:
    """``graph`` has just come to rest in its current status."""
    path = f"/knowledge-graphs/{graph.pk}"
    if graph.status == GraphStatus.FAILED:
        title = _("Your graph “{name}” stopped").format(name=graph.name)
        notify_problem(graph.user_id, title, path=path, key=occurrence(_name(graph.pk)))
        return
    action_label = ""
    if graph.status == GraphStatus.AWAITING_APPROVAL:
        title = _("Your graph “{name}” is waiting for you")
        message = _("Check the cost and approve it to read the relationships.")
        action_label = _("Review cost")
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
        action_label=action_label,
        key=occurrence(_name(graph.pk)),
    )
