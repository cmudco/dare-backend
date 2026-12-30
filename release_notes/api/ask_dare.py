"""What Ask DARE is told about DARE's news beyond its API."""

from mcp.domain.ask_dare import NOT_OFFERED, Note

RELEASE_NOTES = {
    "list": Note(
        name="read_release_notes",
        does="What is new in DARE, newest first.",
        words="whats new changes updates version features",
        shows=("version", "title", "summary", "published_at", "items"),
    ),
    "retrieve": NOT_OFFERED,
    "unseen": NOT_OFFERED,
    "seen": NOT_OFFERED,
}
