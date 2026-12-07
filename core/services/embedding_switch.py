"""Switching the deployment to another embedding model."""

import openai
from django.contrib.auth import get_user_model
from django.db import transaction
from google.genai import errors as genai_errors

from config import env
from core.helpers.embeddings import PROBE_TEXT, EmbeddingClient
from core.models import PlatformSettings
from core.services.embedding_settings import active_embedding, collection_for
from files.tasks import reembed_all_files
from users.constants import VectorDBChoice


class EmbeddingModelUnusable(ValueError):
    pass


def usable_dimensions(model: str) -> int:
    """The vector size DARE will store for ``model``, after checking that the
    provider embeds with it at that size."""
    probe = EmbeddingClient(model=model)
    try:
        native = probe.native_dimensions()
        # Endpoints that ignore the size field always return the native size.
        dimensions = (
            min(native, env.EMBEDDING_DIMENSIONS) if probe.send_dimensions else native
        )
        client = EmbeddingClient(model=model, dimensions=dimensions)
        measured = len(client.create_embeddings(PROBE_TEXT))
    except (openai.OpenAIError, genai_errors.APIError) as error:
        raise EmbeddingModelUnusable(
            f"{model} could not embed text: {error}"
        ) from error
    if measured != dimensions:
        raise EmbeddingModelUnusable(
            f"{model} returned {measured} dimensions instead of {dimensions}."
        )
    current = active_embedding().dimensions
    if dimensions != current and _pinecone_in_use():
        raise EmbeddingModelUnusable(
            f"{model} makes {dimensions}-dimension vectors, but the Pinecone index "
            f"holds {current}."
        )
    return dimensions


def switch_embedding_model(model: str, dimensions: int) -> None:
    """Make ``model`` the active embedding model and re-embed every document
    into its own collection. An empty ``model`` returns to the environment's."""
    settings, _created = PlatformSettings.objects.get_or_create(
        pk=PlatformSettings.SINGLETON_ID
    )
    settings.embedding_model = model
    settings.embedding_dimensions = dimensions if model else None
    settings.embedding_collection = collection_for(model, dimensions) if model else ""
    settings.save(
        update_fields=[
            "embedding_model",
            "embedding_dimensions",
            "embedding_collection",
            "updated_at",
        ]
    )
    transaction.on_commit(reembed_all_files.delay)


def _pinecone_in_use() -> bool:
    return get_user_model().objects.filter(vector_db=VectorDBChoice.PINECONE).exists()
