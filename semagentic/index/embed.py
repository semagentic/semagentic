"""The embedding models an index can be built with, and the request each takes.

Only the gateway calls :func:`embed_texts`. An embedding request spends the
user's API key, which the gateway attaches by the request's host, so root asks
the gateway for the vectors of a build and holds no key itself.

A model is named ``<provider>/<model>``, as a task's own model is.
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from typing import Callable, Dict, List

from ..runtime.errors import ProviderError


@dataclass(frozen=True)
class EmbeddingModel:
    id: str
    # What the editor shows for it.
    label: str
    url: str
    # The name the provider knows it by.
    model: str
    # The stored key the request is paid with, by the name Manage secrets shows.
    secret: str


EMBEDDING_MODELS: Dict[str, EmbeddingModel] = {
    model.id: model
    for model in (
        EmbeddingModel(
            id="openai/text-embedding-3-small",
            label="OpenAI text-embedding-3-small",
            url="https://api.openai.com/v1/embeddings",
            model="text-embedding-3-small",
            secret="OPENAI_API_KEY",
        ),
    )
}

# Sends one JSON body to a URL and returns the JSON object it answers.
Post = Callable[[str, dict], dict]


def embed_texts(model_id: str, texts: List[str], post: Post) -> List[bytes]:
    """One vector for each of ``texts``, in order, each as little-endian float32 bytes.

    Asked for as base64, which is those bytes exactly: a vector written out as
    decimal numbers is several times the size and is rounded on the way.
    """
    model = EMBEDDING_MODELS.get(model_id)
    if model is None:
        raise ProviderError(f"{model_id!r} is not an embedding model this build knows", code="index.embed.unknown_model")
    if not texts:
        return []
    reply = post(model.url, {"model": model.model, "input": list(texts), "encoding_format": "base64"})
    rows = reply.get("data") if isinstance(reply, dict) else None
    if not isinstance(rows, list) or len(rows) != len(texts):
        raise ProviderError(f"{model.label} did not answer one vector for each text", code="index.embed.reply_malformed")
    vectors: List[bytes] = [b""] * len(texts)
    try:
        for position, row in enumerate(rows):
            vectors[int(row.get("index", position))] = base64.b64decode(row["embedding"], validate=True)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, binascii.Error):
        raise ProviderError(f"{model.label} answered a vector that could not be read", code="index.embed.vector_unreadable")
    if not all(vectors):
        raise ProviderError(f"{model.label} did not answer one vector for each text", code="index.embed.reply_malformed")
    return vectors
