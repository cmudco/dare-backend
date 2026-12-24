"""Copy a project into an account: the owner duplicating it, or a recipient of a share."""

from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils.translation import gettext as _

from files.models import File
from files.services.file_copy_service import copy_file_to_user, read_file_bytes
from libraries.models import SharedLibrary, UserLibraryAccess
from projects.constants import PROJECT_NAME_MAX_LENGTH
from projects.models import PersonalProject
from prompts.services.cloning_service import PromptCloningService
from sharing.services.sharing_service import SharingService
from workflows.constants import WorkflowKind
from workflows.services.workflow_cloning_service import WorkflowCloningService


def published_projects(user) -> QuerySet:
    """Projects other people have opened to everyone, newest first."""
    return (
        PersonalProject.active_objects.filter(is_published=True)
        .exclude(user=user)
        .select_related("user")
        .order_by("-updated_at")
    )


def cloneable_project(user, project_id: int) -> PersonalProject:
    """The project if `user` owns it, was shared it, or it is published."""
    project = (
        PersonalProject.active_objects.select_related("user", "prompt")
        .filter(pk=project_id)
        .first()
    )
    if project is None or not (
        project.user_id == user.id
        or project.is_published
        or SharingService.can_access(user, "project", project_id)
    ):
        raise PersonalProject.DoesNotExist
    return project


def _source_documents(project: PersonalProject):
    """The project's documents, picked directly or through its folders."""
    return (
        File.active_objects.filter(user=project.user, is_media=False)
        .filter(Q(personal_projects=project) | Q(folders__personal_projects=project))
        .distinct()
        .order_by("id")
    )


def _duplicate_name(name: str) -> str:
    suffix = _(" (copy)")
    return name[: PROJECT_NAME_MAX_LENGTH - len(suffix)] + suffix


@transaction.atomic
def clone_project(source: PersonalProject, user) -> PersonalProject:
    """Create `user`'s own project from `source`; chats and memory are not copied.

    A recipient gets independent copies of the prompt, files and workflows and
    never the owner's LiteLLM key. Folders are flattened into the copy's files.
    The owner duplicating their own project keeps pointing at their own sources.
    """
    is_own = source.user_id == user.id
    clone = PersonalProject.objects.create(
        user=user,
        forked_from_user=SharingService.origin_of_copy(source, user),
        name=_duplicate_name(source.name) if is_own else source.name,
        icon=source.icon,
        description=source.description,
        prompt=(
            PromptCloningService.clone_to_user(source.prompt, user)
            if source.prompt
            else None
        ),
        default_model=source.default_model,
        default_litellm_key=source.default_litellm_key if is_own else None,
        default_litellm_model_name=source.default_litellm_model_name if is_own else "",
        web_search_enabled=source.web_search_enabled,
        artifacts_enabled=source.artifacts_enabled,
        memory_enabled=source.memory_enabled,
        memory_scope=source.memory_scope,
        source_mode=source.source_mode,
    )
    workflows = source.workflows.filter(
        kind=WorkflowKind.USER, is_active=True, is_deleted=False
    )
    if is_own:
        clone.files.set(source.files.all())
        clone.folders.set(source.folders.all())
        clone.libraries.set(source.libraries.all())
        clone.workflows.set(workflows)
        return clone

    clone.files.set(
        copy_file_to_user(original, user, read_file_bytes(original))
        for original in _source_documents(source)
    )
    clone.libraries.set(
        SharedLibrary.active_objects.filter(
            personal_projects=source,
            pk__in=UserLibraryAccess.active_objects.filter(user=user).values(
                "library_id"
            ),
        )
    )
    cloning = WorkflowCloningService()
    clone.workflows.set(
        cloning.clone_workflow(workflow, target_user=user) for workflow in workflows
    )
    return clone
