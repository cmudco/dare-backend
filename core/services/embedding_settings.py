"""The embedding model that documents and search queries use.

An admin picks it in Platform settings; until then the EMBEDDING_* environment
variables decide. Each picked model gets its own Weaviate collection, because
vectors from two models can't be searched together.
"""

import re
from dataclasses import dataclass

from django.conf import settings

from config import env
from core.models import PlatformSettings


@dataclass(frozen=True)
class ActiveEmbedding:
    model: str
    dimensions: int
    collection: str


def active_embedding() -> ActiveEmbedding:
    row = PlatformSettings.objects.filter(pk=PlatformSettings.SINGLETON_ID).first()
    if row and row.embedding_model:
        return ActiveEmbedding(
            row.embedding_model, row.embedding_dimensions, row.embedding_collection
        )
    return ActiveEmbedding(
        env.EMBEDDING_MODEL,
        env.EMBEDDING_DIMENSIONS,
        settings.WEAVIATE["COLLECTION_NAME"],
    )


def collection_for(model: str, dimensions: int) -> str:
    # Weaviate collection names allow only letters, digits and underscores.
    slug = re.sub(r"[^A-Za-z0-9]+", "_", model).strip("_")
    return f"{settings.WEAVIATE['COLLECTION_NAME']}_{slug}_{dimensions}"
