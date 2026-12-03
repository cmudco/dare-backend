import math
from typing import Iterator, List, Optional

from google import genai
from google.genai import types as genai_types
from openai import OpenAI

from config import env
from core.helpers import vertex
from core.services.embedding_settings import active_embedding

# Vertex caps each request at 250 inputs on the predict API and 100 on
# batchEmbedContents (Gemini models), and at 20,000 tokens in total.
VERTEX_MAX_INPUTS = 100
VERTEX_MAX_TOKENS = 20_000
PROBE_TEXT = "dimension probe"


class EmbeddingClient:
    """Embeds text with the deployment's embedding provider: an OpenAI-compatible
    endpoint or Vertex AI.

    Without an explicit model, each call uses the active embedding model, so an
    admin's switch takes effect without a restart.
    """

    def __init__(
        self,
        *,
        provider: Optional[str] = None,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        dimensions: Optional[int] = None,
        send_dimensions: Optional[bool] = None,
    ):
        self.provider = provider or env.EMBEDDING_PROVIDER
        self.base_url = base_url if base_url is not None else env.EMBEDDING_BASE_URL
        self.api_key = api_key if api_key is not None else env.EMBEDDING_API_KEY
        self._model = model
        self._dimensions = dimensions
        # Many local servers reject the `dimensions` field; OpenAI honours it.
        if send_dimensions is None:
            send_dimensions = self.base_url is None
        self.send_dimensions = send_dimensions
        self._openai: Optional[OpenAI] = None
        self._vertex: Optional[genai.Client] = None

    @property
    def model(self) -> str:
        return self._model or active_embedding().model

    @property
    def dimensions(self) -> int:
        return self._dimensions or active_embedding().dimensions

    @property
    def is_configured(self) -> bool:
        if self.provider == "vertexai":
            return True
        return bool(self.api_key or self.base_url)

    def create_embeddings(self, text: str) -> List[float]:
        return self.create_batch_embeddings([text])[0]

    def create_batch_embeddings(self, texts: List[str]) -> List[List[float]]:
        if self.provider == "vertexai":
            return self._embed_vertex(texts)
        return self._embed_openai(texts)

    def served_models(self) -> List[str]:
        """Embedding models the provider offers. A custom endpoint (LiteLLM, a
        local server) lists everything it serves; OpenAI and Vertex list every
        model, so only their embedding models are kept."""
        if self.provider == "vertexai":
            names = [
                model.name.rsplit("/", 1)[-1]
                for model in self._vertex_client().models.list()
            ]
        else:
            names = [model.id for model in self._openai_client().models.list()]
            if self.base_url:
                return sorted(names)
        return sorted(name for name in names if "embed" in name)

    def native_dimensions(self) -> int:
        """Length of the model's vectors when no size is requested."""
        if self.provider == "vertexai":
            response = self._vertex_client().models.embed_content(
                model=self.model, contents=[PROBE_TEXT]
            )
            return len(response.embeddings[0].values)
        response = self._openai_client().embeddings.create(
            model=self.model, input=[PROBE_TEXT]
        )
        return len(response.data[0].embedding)

    def _openai_client(self) -> OpenAI:
        if self._openai is None:
            self._openai = OpenAI(api_key=self.api_key or "", base_url=self.base_url)
        return self._openai

    def _vertex_client(self) -> genai.Client:
        if self._vertex is None:
            self._vertex = vertex.gemini_client(env.GOOGLE_CLOUD_LOCATION)
        return self._vertex

    def _embed_openai(self, texts: List[str]) -> List[List[float]]:
        kwargs = {"model": self.model, "input": texts}
        if self.send_dimensions:
            kwargs["dimensions"] = self.dimensions
        response = self._openai_client().embeddings.create(**kwargs)
        return [item.embedding for item in response.data]

    def _embed_vertex(self, texts: List[str]) -> List[List[float]]:
        model = self.model
        config = genai_types.EmbedContentConfig(output_dimensionality=self.dimensions)
        vectors: List[List[float]] = []
        for batch in _vertex_batches(texts):
            response = self._vertex_client().models.embed_content(
                model=model, contents=batch, config=config
            )
            vectors.extend(embedding.values for embedding in response.embeddings)
        return vectors


def _estimated_tokens(text: str) -> int:
    # Three characters per token over-counts English, which keeps us under the cap.
    return math.ceil(len(text) / 3)


def _vertex_batches(texts: List[str]) -> Iterator[List[str]]:
    batch: List[str] = []
    tokens = 0
    for text in texts:
        cost = _estimated_tokens(text)
        if batch and (
            len(batch) >= VERTEX_MAX_INPUTS or tokens + cost > VERTEX_MAX_TOKENS
        ):
            yield batch
            batch, tokens = [], 0
        batch.append(text)
        tokens += cost
    if batch:
        yield batch
