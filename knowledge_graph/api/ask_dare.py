"""What Ask DARE is told about knowledge graphs beyond their API."""

from mcp.domain.ask_dare import NOT_OFFERED, Effect, Note, told

GRAPHS = {
    "create": Note(
        name="create_graph",
        does="Build a knowledge graph from files: it links the people, places and "
        "things they name. This step is free. Finding stated relationships comes "
        "after it and costs money, which the user approves separately.",
        words="new graph connect entities documents make",
        title="Build the knowledge graph “{name}”",
        button="Build graph",
        inputs={
            "name": told("Name of the graph.", required=True),
            "description": told("What it is about, one sentence.", "About"),
            "file_ids": told("Processed files to read.", "Files"),
            "folder_ids": told("Folders to read.", "Folders"),
        },
        needs_one_of=("file_ids", "folder_ids"),
    ),
    "retrieve": Note(
        name="get_graph",
        does="One graph's state: its files, how far reading got, its error, and the "
        "relationship types found or suggested.",
        words="status progress details",
    ),
    "names": Note(
        name="list_graph_names",
        does="The people, places and things a graph found, and the spellings joined "
        "under each.",
        words="entities people places clusters who",
    ),
    "estimate": Note(
        name="get_graph_price",
        does="What finding relationship types and reading relationships in a graph "
        "would cost, in US dollars.",
        words="cost estimate relationships",
    ),
    "partial_update": Note(
        name="change_graph",
        does="Rename a knowledge graph or change its description.",
        words="rename edit",
        title="Change the graph “{graph_id}”",
        inputs={
            "name": told("New name.", "New name"),
            "description": told("New description.", "About"),
        },
    ),
    "recheck_names": Note(
        name="recheck_graph_names",
        does="Look again for different spellings of the same name in a graph. Free, but "
        "names it joins or separates can change relationships already found.",
        words="merge duplicates spelling entities",
        title="Check the names in “{graph_id}” again",
        button="Check names",
        inputs={},
    ),
    "discover": Note(
        name="suggest_graph_relationships",
        does="Have a model suggest which types of relationships to look for in a "
        "graph.",
        words="discover relations goal",
        effect=Effect.SPENDS,
        title="Suggest relationship types for “{graph_id}”",
        button="Suggest types",
        inputs={"goal": told("What the user wants to find out.", "Looking for")},
        price_at="estimate/",
        price_field="discovery_cost",
    ),
    "add_label": Note(
        name="add_graph_relationship_type",
        does="Add a relationship type for a graph to look for, such as “funded by”.",
        words="label relation accept suggested",
        effect=Effect.ADDS,
        title="Look for “{name}” in “{graph_id}”",
        button="Add type",
        inputs={
            "name": told("The type, in a few words.", required=True),
            "description": told("When it applies.", "Means"),
            "two_way": told(
                "True when it reads the same from both sides, such as “married to”.",
                "Both ways",
            ),
        },
        shows=(),
        opens="/knowledge-graphs/{graph_id}",
    ),
    "approve": Note(
        name="read_graph_relationships",
        does="Have a model read a graph's files and record the relationships of the "
        "types it looks for. It needs at least one type.",
        words="approve build relations start",
        effect=Effect.SPENDS,
        title="Read the relationships in “{graph_id}”",
        button="Read them",
        inputs={
            "new_files_only": told(
                "Read only documents added since the last time.", "New files only"
            )
        },
        price_at="estimate/",
        price_field="build.cost",
        price_when={"new_files_only": "new_files.cost"},
    ),
    # list_my_graphs answers the first; the page that draws a graph needs the others.
    "list": NOT_OFFERED,
    "graph_view": NOT_OFFERED,
    "cluster_detail": NOT_OFFERED,
    "eval_report": NOT_OFFERED,
    "ask": NOT_OFFERED,
    "label_detail": NOT_OFFERED,
    "merge": NOT_OFFERED,
    "separate": NOT_OFFERED,
}
