from prompts.models import Prompt
from sharing.services.sharing_service import SharingService


class PromptCloningService:
    """Service for cloning prompts into a target user's workspace."""

    @staticmethod
    def clone_to_user(source_prompt: Prompt, user) -> Prompt:
        """Create a user-owned copy of a prompt."""
        cloned_prompt = Prompt(
            user=user,
            title=f"COPY OF - {source_prompt.title}",
            content=source_prompt.content,
            version=1,
            parent=None,
            forked_from_user=SharingService.origin_of_copy(source_prompt, user),
        )
        cloned_prompt.save()
        return cloned_prompt
