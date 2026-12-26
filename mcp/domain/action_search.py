"""Finds the actions that fit a request, by the words they share."""

import re
from typing import Iterable, List

from mcp.domain.dare_actions import Action

_NOISE = frozenset(
    "a an and are be can could do for from i in into is it me my of on or please "
    "that the their them this to user want with would you your".split()
)


def _words(text: str) -> List[str]:
    return [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _NOISE]


def _alike(asked: str, known: str) -> bool:
    """Equal, or the same word with another ending (file, files; share, sharing)."""
    if asked == known:
        return True
    shorter, longer = sorted((asked, known), key=len)
    stem = shorter[:-1] if len(shorter) > 4 and shorter.endswith("e") else shorter
    return len(stem) >= 4 and longer.startswith(stem)


def _score(asked: List[str], action: Action) -> int:
    fields = (
        (4, _words(action.name.replace("_", " "))),
        (2, _words(action.words)),
        (2, _words(action.area)),
        (1, _words(action.does)),
    )
    return sum(
        max(
            (w for w, known in fields if any(_alike(word, k) for k in known)), default=0
        )
        for word in asked
    )


def best_matches(query: str, actions: Iterable[Action], limit: int) -> List[Action]:
    asked = _words(query)
    scored = [(_score(asked, action), action) for action in actions]
    ranked = sorted((s for s in scored if s[0]), key=lambda s: -s[0])
    return [action for _, action in ranked[:limit]]
