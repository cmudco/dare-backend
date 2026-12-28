"""What Ask DARE is told about files, folders and tags beyond their API."""

from feature_flags.constants import ENABLE_RAG
from mcp.domain.ask_dare import NOT_OFFERED, Effect, Kind, Note, many, text, told

FILES = {
    "content_search": Note(
        name="search_inside_files",
        does="Find which files contain a word or phrase, with the passage and page.",
        words="find text content document mentions contains",
        inputs={
            "q": text("Word or phrase to look for.", max_length=200, required=True)
        },
        shows=("file_id", "snippet", "page"),
        flag=ENABLE_RAG,
    ),
    "document_map": Note(
        name="get_file_outline",
        does="A document's sections and how many passages it was split into.",
        words="structure headings table of contents chapters sections chunks",
        shows=("id", "name", "structured", "counts", "sections"),
        flag=ENABLE_RAG,
    ),
    "tokens": Note(
        name="get_file_size_in_tokens",
        does="How many tokens a file takes when a model reads it in full.",
        words="length cost size tokens long",
    ),
    "deleted": Note(
        name="list_deleted_files",
        does="Files in Recently deleted, which can still be restored.",
        words="trash bin recover lost removed",
        shows=("id", "name", "deleted_at"),
    ),
    "restore": Note(
        name="restore_files",
        does="Bring files back from Recently deleted.",
        words="trash undelete recover bring back removed",
        effect=Effect.ADDS,
        title="Restore deleted files",
        button="Restore",
        inputs={
            "file_ids": many(
                Kind.DELETED_FILE,
                "Ids from list_deleted_files.",
                "Files",
                required=True,
            )
        },
        shows=(),
    ),
    "partial_update": Note(
        name="rename_file",
        does="Give a file another name. Keep its extension.",
        title="Rename “{file_id}”",
        button="Rename",
        inputs={"name": told("New name.", "New name", required=True)},
    ),
    # list_my_files and propose_changes cover these.
    "list": NOT_OFFERED,
    "retrieve": NOT_OFFERED,
    "reprocess": NOT_OFFERED,
    "bulk_tags": NOT_OFFERED,
    "bulk_untag": NOT_OFFERED,
    "move_files_to_folder": NOT_OFFERED,
    # Adding a file, and agreeing to the price of a scan, is for the user.
    "create": NOT_OFFERED,
    "import_file": NOT_OFFERED,
    "approve_ocr": NOT_OFFERED,
    # They serve the pages that show a document, or only SyftBox.
    "document_map_chunk": NOT_OFFERED,
    "element_image": NOT_OFFERED,
    "get_files_by_owner": NOT_OFFERED,
    "get_job_statuses": NOT_OFFERED,
    "index_health": NOT_OFFERED,
    "share": NOT_OFFERED,
    "share_public": NOT_OFFERED,
    "shared": NOT_OFFERED,
    "shares": NOT_OFFERED,
    "structure": NOT_OFFERED,
    "viewer_capabilities": NOT_OFFERED,
    "vision_models": NOT_OFFERED,
}

FILE_CONTENT = {"get": NOT_OFFERED}

FOLDERS = {
    "list": Note(
        does="The user's folders and how many files each holds.",
        shows=("id", "name", "file_count"),
    ),
    "create": Note(
        does="Make an empty folder. To make one with files in it, use propose_changes.",
        words="new directory",
        button="Create folder",
        inputs={"name": told("Folder name.", required=True)},
    ),
    "partial_update": Note(
        name="rename_folder",
        does="Give a folder another name.",
        title="Rename the folder “{folder_id}”",
        button="Rename",
        inputs={"name": told("New name.", "New name", required=True)},
    ),
    "retrieve": NOT_OFFERED,
    "add_files": NOT_OFFERED,
}

TAGS = {
    "list": Note(
        does="The tags the user can put on files and how many files have each.",
        words="labels",
        shows=("id", "label", "file_count"),
    ),
    "create": Note(
        does="Make a tag. To put it on files at once, use propose_changes.",
        words="new label",
        button="Create tag",
        inputs={"label": told("Tag name.", required=True)},
    ),
    "partial_update": Note(
        name="rename_tag",
        does="Give one of the user's own tags another name.",
        words="label",
        title="Rename the tag “{tag_id}”",
        button="Rename",
        inputs={"label": told("New name.", "New name", required=True)},
    ),
    "retrieve": NOT_OFFERED,
}
