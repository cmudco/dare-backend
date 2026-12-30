"""What a downloaded file is called."""

import re

# Spaces, control characters and what Windows forbids. Every script keeps its letters.
_NOT_IN_FILE_NAMES = re.compile(r'[\s_\x00-\x1f\x7f-\x9f/\\:*?"<>|]+')
_LONGEST_STEM = 80


def pdf_file_name(title: str) -> str:
    """``Park Visits: 2024`` is saved as ``park_visits_2024.pdf``."""
    stem = _NOT_IN_FILE_NAMES.sub("_", title.lower())[:_LONGEST_STEM].strip("_.")
    return f"{stem or 'artifact'}.pdf"
