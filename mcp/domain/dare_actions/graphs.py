from feature_flags.constants import ENABLE_RAG
from mcp.domain.dare_actions.types import Action, Effect, Kind, many, one, switch, text

AREA = "Knowledge graphs"
_GRAPH = "/api/knowledge-graphs/{graph_id}/"
_PAGE = "/knowledge-graphs/{graph_id}"
_THE_GRAPH = one(Kind.GRAPH, "Id from list_my_graphs.")
_SHOWN = ("id", "name", "status_label")
_ESTIMATE = _GRAPH + "estimate/"

ACTIONS = (
    Action(
        name="create_graph",
        area=AREA,
        effect=Effect.ADDS,
        method="POST",
        path="/api/knowledge-graphs/",
        does="Build a knowledge graph from files: it links the people, places and "
        "things they name. This step is free. Finding stated relationships comes "
        "after it and costs money, which the user approves separately.",
        title="Build the knowledge graph “{name}”",
        button="Build graph",
        words="new graph connect entities documents make",
        inputs={
            "name": text("Name of the graph.", max_length=200, required=True),
            "description": text(
                "What it is about, one sentence.", "About", max_length=500
            ),
            "file_ids": many(Kind.FILE, "Processed files to read.", "Files", limit=500),
            "folder_ids": many(Kind.FOLDER, "Folders to read.", "Folders"),
        },
        needs_one_of=("file_ids", "folder_ids"),
        shows=_SHOWN,
        opens="/knowledge-graphs/{id}",
        flag=ENABLE_RAG,
    ),
    Action(
        name="get_graph",
        area=AREA,
        effect=Effect.READS,
        method="GET",
        path=_GRAPH,
        does="One graph's state: its files, how far reading got, its error, and the "
        "relationship types found or suggested.",
        words="status progress details",
        inputs={"graph_id": _THE_GRAPH},
        flag=ENABLE_RAG,
    ),
    Action(
        name="list_graph_names",
        area=AREA,
        effect=Effect.READS,
        method="GET",
        path=_GRAPH + "names/",
        does="The people, places and things a graph found, and the spellings joined "
        "under each.",
        words="entities people places clusters who",
        inputs={"graph_id": _THE_GRAPH},
        flag=ENABLE_RAG,
    ),
    Action(
        name="get_graph_price",
        area=AREA,
        effect=Effect.READS,
        method="GET",
        path=_ESTIMATE,
        does="What finding relationship types and reading relationships in a graph "
        "would cost, in US dollars.",
        words="cost estimate relationships",
        inputs={"graph_id": _THE_GRAPH},
        flag=ENABLE_RAG,
    ),
    Action(
        name="change_graph",
        area=AREA,
        effect=Effect.CHANGES,
        method="PATCH",
        path=_GRAPH,
        does="Rename a knowledge graph or change its description.",
        title="Change the graph “{graph_id}”",
        words="rename edit",
        inputs={
            "graph_id": _THE_GRAPH,
            "name": text("New name.", "New name", max_length=200),
            "description": text("New description.", "About", max_length=500),
        },
        shows=_SHOWN,
        puts_back=True,
        opens=_PAGE,
        flag=ENABLE_RAG,
    ),
    Action(
        name="recheck_graph_names",
        area=AREA,
        effect=Effect.CHANGES,
        method="POST",
        path=_GRAPH + "recheck-names/",
        does="Look again for different spellings of the same name in a graph. Free, but "
        "names it joins or separates can change relationships already found.",
        title="Check the names in “{graph_id}” again",
        button="Check names",
        words="merge duplicates spelling entities",
        inputs={"graph_id": _THE_GRAPH},
        shows=_SHOWN,
        opens=_PAGE,
        flag=ENABLE_RAG,
    ),
    Action(
        name="suggest_graph_relationships",
        area=AREA,
        effect=Effect.SPENDS,
        method="POST",
        path=_GRAPH + "discover/",
        does="Have a model suggest which types of relationships to look for in a graph.",
        title="Suggest relationship types for “{graph_id}”",
        button="Suggest types",
        words="discover relations goal",
        inputs={
            "graph_id": _THE_GRAPH,
            "goal": text(
                "What the user wants to find out.", "Looking for", max_length=300
            ),
        },
        shows=_SHOWN,
        price_path=_ESTIMATE,
        price_field="discovery_cost",
        opens=_PAGE,
        flag=ENABLE_RAG,
    ),
    Action(
        name="add_graph_relationship_type",
        area=AREA,
        effect=Effect.ADDS,
        method="POST",
        path=_GRAPH + "labels/",
        does="Add a relationship type for a graph to look for, such as “funded by”.",
        title="Look for “{name}” in “{graph_id}”",
        button="Add type",
        words="label relation accept suggested",
        inputs={
            "graph_id": _THE_GRAPH,
            "name": text("The type, in a few words.", max_length=48, required=True),
            "description": text("When it applies.", "Means", max_length=200),
            "two_way": switch(
                "True when it reads the same from both sides, such as “married to”.",
                "Both ways",
            ),
        },
        opens=_PAGE,
        flag=ENABLE_RAG,
    ),
    Action(
        name="read_graph_relationships",
        area=AREA,
        effect=Effect.SPENDS,
        method="POST",
        path=_GRAPH + "approve/",
        does="Have a model read a graph's files and record the relationships of the "
        "types it looks for. It needs at least one type.",
        title="Read the relationships in “{graph_id}”",
        button="Read them",
        words="approve build relations start",
        inputs={
            "graph_id": _THE_GRAPH,
            "new_files_only": switch(
                "Read only documents added since the last time.", "New files only"
            ),
        },
        shows=_SHOWN,
        price_path=_ESTIMATE,
        price_field="build.cost",
        price_when={"new_files_only": "new_files.cost"},
        opens=_PAGE,
        flag=ENABLE_RAG,
    ),
)
