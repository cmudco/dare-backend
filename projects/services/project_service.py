"""Use cases for personal projects: listing, new-chat defaults, deletion, memory scope."""

from dataclasses import dataclass
from typing import AbstractSet, Collection, Dict, Iterable, List, Optional, Tuple

from django.db import transaction
from django.db.models import Count, Max, Q, QuerySet
from django.db.models.functions import Coalesce, Greatest
from django.utils import timezone

from conversations.constants import DEFAULT_MAX_INPUT_TOKENS
from conversations.models import LLM, Conversation
from conversations.services.reply_news import chat_moves_on
from core.services.model_ref import model_ref
from core.services.token_counting import measure_files
from files.constants import FileStatus
from files.models import File
from libraries.models import UserLibraryAccess
from notifications.services import announce
from projects.constants import ProjectMemoryScope, ProjectSourceMode
from projects.models import PersonalProject
from prompts.services.prompt_service import PromptService, PromptServiceError
from sharing.services.sharing_service import SharingService

# The chat fields that say what it reads or searches.
CHAT_SOURCES = frozenset(
    {
        "selected_file_ids",
        "selected_embedding_ids",
        "selected_folder_ids",
        "selected_read_folder_ids",
        "selected_library_ids",
        "selected_graph_ids",
    }
)

_LIVE_CHATS = Q(conversations__is_active=True, conversations__is_deleted=False)


@dataclass(frozen=True)
class ProjectChatSources:
    file_ids: Tuple[int, ...]
    library_ids: Tuple[int, ...]


def full_files_token_budget(llm: Optional[LLM]) -> int:
    return llm.max_input_tokens if llm else DEFAULT_MAX_INPUT_TOKENS


def project_model_ref(project: PersonalProject) -> Optional[str]:
    """Picker id of the project's default model, in the same form chats use."""
    return model_ref(
        project.default_model_id,
        project.default_litellm_key_id,
        project.default_litellm_model_name,
    )


def owned_projects(user) -> QuerySet:
    """The user's projects with chat counts, most recently active first."""
    return (
        PersonalProject.active_objects.filter(user=user)
        .annotate(
            conversation_count=Count("conversations", filter=_LIVE_CHATS),
            last_activity_at=Greatest(
                "updated_at",
                Coalesce(
                    Max("conversations__created_at", filter=_LIVE_CHATS),
                    "updated_at",
                ),
            ),
        )
        .select_related("prompt")
        .prefetch_related("files", "folders", "libraries", "workflows")
        .order_by("-last_activity_at", "-id")
    )


def _document_files(user) -> QuerySet:
    return File.active_objects.filter(user=user, is_media=False)


def selected_source_files(
    user, file_ids: Iterable[int], folder_ids: Iterable[int]
) -> QuerySet:
    """The user's documents picked directly or through the given folders."""
    ids = _document_files(user).filter(
        Q(id__in=list(file_ids))
        | Q(folders__id__in=list(folder_ids), folders__user=user)
    )
    return _document_files(user).filter(id__in=ids.values("id"))


def resolve_chat_sources(project: PersonalProject) -> ProjectChatSources:
    """Expand the project's files, folders and libraries into chat selections.

    Folders are expanded at chat creation, so files added to a folder later
    reach new chats but never rewrite an existing chat's selection.
    """
    files = _document_files(project.user).filter(
        Q(personal_projects=project) | Q(folders__personal_projects=project)
    )
    file_ids = tuple(files.order_by("id").values_list("id", flat=True).distinct())
    library_ids = tuple(
        UserLibraryAccess.active_objects.filter(
            user=project.user, library__personal_projects=project
        )
        .order_by("library_id")
        .values_list("library_id", flat=True)
        .distinct()
    )
    return ProjectChatSources(file_ids=file_ids, library_ids=library_ids)


def chat_reads_full_files(project: PersonalProject, file_ids: Tuple[int, ...]) -> bool:
    """Full files only while they fit; folders that grew past the limit search."""
    if project.source_mode != ProjectSourceMode.FULL or not file_ids:
        return False
    files = _document_files(project.user).filter(id__in=file_ids)
    budget = full_files_token_budget(project.default_model)
    return measure_files(files, project.default_model, project.user).fits(budget)


def start_chat_in_project(
    conversation: Conversation, chosen: AbstractSet[str] = frozenset()
) -> None:
    """Copy the project's defaults onto a freshly created chat, except for the
    fields already ``chosen`` for it.

    Runs after the user's default prompt is applied, so a project prompt wins.
    """
    project = conversation.project
    defaults = {
        "web_search_enabled": project.web_search_enabled,
        "artifacts_enabled": project.artifacts_enabled,
        "memory_enabled": project.memory_enabled,
    }
    if project.prompt_id:
        defaults["prompt"] = project.prompt
    if project.default_model_id:
        defaults["selected_model"] = project.default_model
    # A chat opened on a document is about that one, not the whole project.
    if not chosen & CHAT_SOURCES:
        defaults.update(_chat_sources(project))
    defaults = {
        field: value for field, value in defaults.items() if field not in chosen
    }
    for field, value in defaults.items():
        setattr(conversation, field, value)
    conversation.save(update_fields=[*defaults, "updated_at"])
    touch_project(project)


def _chat_sources(project: PersonalProject) -> Dict[str, List[int]]:
    """The project's sources as a new chat of it picks them."""
    sources = resolve_chat_sources(project)
    if chat_reads_full_files(project, sources.file_ids):
        read, searched = list(sources.file_ids), []
    else:
        # A document dropped into a chat has no search index: read it in full.
        unindexed = set(
            _document_files(project.user)
            .filter(id__in=sources.file_ids, status=FileStatus.STORED)
            .values_list("id", flat=True)
        )
        read = [file_id for file_id in sources.file_ids if file_id in unindexed]
        searched = [file_id for file_id in sources.file_ids if file_id not in unindexed]
    return {
        "selected_file_ids": read,
        "selected_embedding_ids": searched,
        "selected_library_ids": list(sources.library_ids),
    }


def set_project_instructions(project: PersonalProject, instructions: str) -> None:
    """Store instructions as the project's prompt, reusing the Prompts library.

    Editing a linked prompt saves its next version, the same as editing it on
    the Prompts page; an older version the user has since moved past gets a
    fresh prompt instead, because only the latest version can be versioned.
    """
    text = instructions.strip()
    current = project.prompt
    if current is not None and current.content.strip() == text:
        return
    if not text:
        project.prompt = None
    elif current is None:
        project.prompt = PromptService.create_prompt(
            {"title": f"{project.name} instructions", "content": text},
            project.user,
            is_default=False,
        )
    else:
        try:
            project.prompt = PromptService.create_next_version(
                current,
                {"content": text},
                project.user,
                # Versioning the user's default prompt must keep it the default.
                is_default=project.user.default_prompt_id == current.pk,
            )
        except PromptServiceError:
            project.prompt = PromptService.create_prompt(
                {"title": current.title, "content": text},
                project.user,
                is_default=False,
            )
    project.save(update_fields=["prompt", "updated_at"])


def project_holding(user_id: int, relation: str, ids: Collection[int]) -> Optional[int]:
    """The project that holds all of these files or workflows, if just one does."""
    held = Count(relation, filter=Q(**{f"{relation}__in": ids}), distinct=True)
    found = (
        PersonalProject.active_objects.filter(user_id=user_id)
        .annotate(held=held)
        .filter(held=len(ids))
        .values_list("pk", flat=True)[:2]
    )
    return found[0] if len(found) == 1 else None


def touch_project(project: PersonalProject) -> None:
    PersonalProject.objects.filter(pk=project.pk).update(updated_at=timezone.now())


def delete_project(project: PersonalProject, *, delete_conversations: bool) -> int:
    """Delete a project; its chats are deleted too or return to the main list.

    Returns how many chats were deleted or released.
    """
    with transaction.atomic():
        chats = Conversation.active_objects.filter(project=project)
        affected = chats.count()
        if delete_conversations:
            announce(
                chat_moves_on, project.user_id, *chats.values_list("pk", flat=True)
            )
            for conversation in chats:
                conversation.delete()
        SharingService.forget_item("project", project.pk)
        project.delete()
    return affected


def memory_scope_project_id(project_id: Optional[int]) -> Optional[int]:
    """The project whose chats bound memory recall, or None for all memories."""
    if project_id is None:
        return None
    scoped = PersonalProject.active_objects.filter(
        pk=project_id, memory_scope=ProjectMemoryScope.PROJECT
    ).exists()
    return project_id if scoped else None
