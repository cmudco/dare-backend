"""What Ask DARE is told about memories beyond their API."""

from mcp.domain.ask_dare import NOT_OFFERED, Effect, Kind, Note, one, text

MEMORIES = {
    "search": Note(
        name="search_memories",
        does="What DARE remembers about the user on a topic. held is how many more "
        "are on hold, which Settings → Memory shows and nobody may read out.",
        words="facts know about me remembered",
        effect=Effect.READS,
        inputs={"query": text("The topic.", max_length=500, required=True)},
        shows=("held", "items"),
    ),
    "document": Note(
        name="read_memory_summary",
        does="The summary DARE keeps of who the user is and how they work.",
        words="profile about me know",
        shows=("markdown", "updated_at"),
    ),
    "partial_update": Note(
        name="correct_memory",
        does="Correct one thing DARE remembers.",
        words="fix update wrong fact",
        title="Correct a memory",
        button="Correct",
        inputs={
            "memory_id": one(Kind.MEMORY, "Id from search_memories.", "Says now"),
            "content": text(
                "The right version.", "Will say", max_length=2000, required=True
            ),
        },
        # A line of the summary gets a new id with its new wording.
        puts_back=False,
    ),
    "sessions": Note(
        name="search_past_chats",
        does="Find what was said about a topic across all the user's chats, with the "
        "chat each passage is from.",
        words="conversation find discussed earlier remember when history",
        inputs={
            "q": text("What to look for.", max_length=500, required=True),
            "since": text("Only from this date on, as YYYY-MM-DD."),
            "until": text("Only up to this date, as YYYY-MM-DD."),
        },
        shows=("found", "hits"),
    ),
    # The page for managing memories needs these; an answer does not.
    "list": NOT_OFFERED,
    "retrieve": NOT_OFFERED,
    "backfill": NOT_OFFERED,
    "consolidate": NOT_OFFERED,
    "export": NOT_OFFERED,
    "hold": NOT_OFFERED,
    "import_bundle": NOT_OFFERED,
    "import_foreign": NOT_OFFERED,
    "ledger": NOT_OFFERED,
    "recall": NOT_OFFERED,
}
