"""Tags a host asks the model to end a reply with, which the user never sees.

A round that ends a turn may not call tools, so a tag is how the model hands the
host something to act on, such as the next step, along with its answer.
"""

import re
from typing import Dict, Tuple

NEXT_STEP_TAG = "dare-next-step"
TURN_ON_TAG = "dare-turn-on"

_NAMES = (NEXT_STEP_TAG, TURN_ON_TAG)
_CLOSED = re.compile(rf"\s*<({'|'.join(_NAMES)})>(.*?)</\1>", re.DOTALL)
_OPEN = re.compile(rf"\s*<(?:{'|'.join(_NAMES)})>.*\Z", re.DOTALL)
_LONGEST_OPENING = max(len(name) for name in _NAMES) + 2


def split_reply_tags(text: str) -> Tuple[str, Dict[str, str]]:
    """The text to show, and the content of each complete tag.

    A tag that is still being written is hidden too, so none flashes up while the
    reply streams.
    """
    tags = {name: content.strip() for name, content in _CLOSED.findall(text)}
    shown = _OPEN.sub("", _CLOSED.sub("", text))
    start = shown.rfind("<", -_LONGEST_OPENING)
    if start != -1 and any(f"<{name}>".startswith(shown[start:]) for name in _NAMES):
        shown = shown[:start].rstrip()
    return shown, tags
