"""What Ask DARE is told about shared libraries beyond their API."""

from feature_flags.constants import ENABLE_RAG
from mcp.domain.ask_dare import NOT_OFFERED, Effect, Note

LIBRARIES = {
    "list": Note(
        name="browse_shared_libraries",
        does="Ready-made document collections the user can search in chats, and which "
        "ones they added.",
        words="collections sources public",
        shows=("id", "name", "description", "curator", "is_available", "is_added"),
        flag=ENABLE_RAG,
    ),
    "add": Note(
        name="add_shared_library",
        does="Add a shared document collection to the user's sources.",
        words="collection sources subscribe",
        effect=Effect.ADDS,
        title="Add the library “{library_id}”",
        button="Add library",
        inputs={},
        shows=(),
        flag=ENABLE_RAG,
    ),
    "retrieve": NOT_OFFERED,
}
