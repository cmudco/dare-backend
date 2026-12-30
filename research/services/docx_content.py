"""The Word document that the Presenter writes as JSON."""

import logging
from typing import Any, Dict

logger = logging.getLogger(__name__)

DOCX_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {
            "type": "string",
            "description": "Document title displayed at the top of the document.",
        },
        "blocks": {
            "type": "array",
            "description": (
                "Ordered list of document blocks. Start with a level 1 heading, "
                "then use paragraphs, lists, tables, and blockquotes to build "
                "a complete, well-structured document."
            ),
            "items": {
                "type": "object",
                "properties": {
                    "type": {
                        "type": "string",
                        "enum": [
                            "heading",
                            "paragraph",
                            "list",
                            "table",
                            "blockquote",
                            "code",
                        ],
                    },
                    "level": {
                        "type": "integer",
                        # min/max, not an integer enum — Gemini
                        # only accepts string enum values.
                        "minimum": 1,
                        "maximum": 4,
                        "description": "Heading level (1=main section, 2=subsection, 3-4=sub-subsection). Only for heading blocks.",
                    },
                    "text": {
                        "type": "string",
                        "description": "Text content. Required for heading, paragraph, blockquote and code blocks; code keeps its newlines.",
                    },
                    "alignment": {
                        "type": "string",
                        "enum": ["left", "center", "right"],
                        "description": "Text alignment. Only for paragraph blocks. Defaults to left.",
                    },
                    "ordered": {
                        "type": "boolean",
                        "description": "Whether the list is numbered (true) or bulleted (false). Only for list blocks.",
                    },
                    "items": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List items. Only for list blocks.",
                    },
                    "headers": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Table column headers. Only for table blocks.",
                    },
                    "rows": {
                        "type": "array",
                        "items": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                        "description": "Table data rows. Each row must have the same number of cells as headers. Only for table blocks.",
                    },
                },
                "required": ["type"],
            },
        },
    },
    "required": ["title", "blocks"],
}


def check_docx_content(arguments: Dict[str, Any]) -> Dict[str, Any]:
    """The checked document under ``doc_config``, or why it cannot be shown."""
    try:
        title = arguments.get("title", "").strip()
        blocks = arguments.get("blocks", [])

        if not title:
            return {
                "success": False,
                "error": "Document title is required",
            }

        # Weaker models flatten the nested schema into a plain `content`
        # string. Coerce that shape into paragraph blocks instead of
        # failing the whole turn.
        if (not isinstance(blocks, list) or not blocks) and isinstance(
            arguments.get("content"), str
        ):
            blocks = [
                {"type": "paragraph", "text": paragraph.strip()}
                for paragraph in arguments["content"].split("\n\n")
                if paragraph.strip()
            ]

        if not isinstance(blocks, list) or not blocks:
            return {
                "success": False,
                "error": (
                    "At least one document block is required. Pass a 'blocks' "
                    'array of objects like {"type": "heading", "level": 1, '
                    '"text": ...} or {"type": "paragraph", "text": ...}.'
                ),
            }

        allowed_alignments = {"left", "center", "right"}
        supported_types = {
            "heading",
            "paragraph",
            "list",
            "table",
            "blockquote",
            "code",
        }

        for index, block in enumerate(blocks):
            if not isinstance(block, dict):
                return {
                    "success": False,
                    "error": f"Block {index + 1} must be an object",
                }

            block_type = block.get("type")
            if block_type not in supported_types:
                return {
                    "success": False,
                    "error": f"Unsupported block type in block {index + 1}: {block_type}",
                }

            if block_type == "heading":
                level = block.get("level")
                text = block.get("text", "").strip()
                if level not in [1, 2, 3, 4] or not text:
                    return {
                        "success": False,
                        "error": f"Heading block {index + 1} requires level 1-4 and text",
                    }

            elif block_type == "paragraph":
                text = block.get("text", "").strip()
                alignment = block.get("alignment", "left")
                if not text:
                    return {
                        "success": False,
                        "error": f"Paragraph block {index + 1} requires text",
                    }
                if alignment not in allowed_alignments:
                    return {
                        "success": False,
                        "error": f"Paragraph block {index + 1} has invalid alignment",
                    }

            elif block_type == "list":
                items = block.get("items", [])
                if not isinstance(items, list) or not items:
                    return {
                        "success": False,
                        "error": f"List block {index + 1} requires items",
                    }

            elif block_type == "blockquote":
                text = block.get("text", "").strip()
                if not text:
                    return {
                        "success": False,
                        "error": f"Blockquote block {index + 1} requires text",
                    }

            elif block_type == "code":
                if not block.get("text", "").strip():
                    return {
                        "success": False,
                        "error": f"Code block {index + 1} requires text",
                    }

            elif block_type == "table":
                headers = block.get("headers", [])
                rows = block.get("rows", [])
                if not isinstance(headers, list) or not headers:
                    return {
                        "success": False,
                        "error": f"Table block {index + 1} requires headers",
                    }
                if not isinstance(rows, list):
                    return {
                        "success": False,
                        "error": f"Table block {index + 1} rows must be a list",
                    }
                header_count = len(headers)
                for row_idx, row in enumerate(rows):
                    if not isinstance(row, list) or len(row) != header_count:
                        return {
                            "success": False,
                            "error": f"Table block {index + 1}, row {row_idx + 1} must have {header_count} cells",
                        }

        return {
            "success": True,
            "doc_config": {
                "title": title,
                "blocks": blocks,
            },
        }
    except Exception as e:
        logger.exception(f"Error checking a Word document: {e}")
        return {
            "success": False,
            "error": str(e),
        }
