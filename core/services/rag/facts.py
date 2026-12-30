"""Stored connections about the names a question asks about, as model context.

Pure: the rows come from an injected loader, so nothing here touches the ORM.
"""

import re
from dataclasses import dataclass
from typing import Callable, Dict, FrozenSet, List, Optional, Sequence, Tuple

FACT_CHAR_BUDGET = 6000
MAX_SOURCES_PER_FACT = 2
# Letters of a relation's first word a question word must start with: "serv"
# lets "serve" and "service" ask about served_in.
STEM_CHARS = 4
# A busy name asked about would otherwise fill the whole budget before the
# names a passage introduces, which a chained question needs next.
PASSAGE_SHARE = 0.4
MAX_FACTS_PER_PASSAGE_NAME = 5

_HEADER = (
    "[stored connections] Facts already read from the files; each was checked "
    "against the passage that states it. They are evidence equal to the passages: "
    "when a connection answers the question, state it and name its file, even if "
    "no passage repeats it. When the question chains, such as who did something "
    "and then a fact about them, follow the first connection to the next; names "
    "the retrieved passages mention are listed for that. {cite}The list is "
    "incomplete: a "
    "connection missing here may still be in the files, so never say something "
    "is false only because it is not listed."
)
_CITE = "Cite a passage with its [S#] tag when one states the same thing. "


@dataclass(frozen=True)
class StoredFact:
    """One passage stating one connection."""

    subject: str
    relation: str
    object: str
    file_name: str
    page: Optional[int] = None
    # 0 joins two names in the question, 1 touches one name, 2 is one further
    step: int = 1
    # Set when the connection is about a name a retrieved passage mentions and
    # the question does not; rank is that name's order across the passages.
    passage_name: str = ""
    passage_rank: int = 0


FactLoader = Callable[
    [
        Optional[int],
        Sequence[int],
        Sequence[int],
        Sequence[str],
        Sequence[Tuple[str, int]],
    ],
    List[StoredFact],
]

Key = Tuple[str, str, str]


def _source(fact: StoredFact) -> str:
    return f"{fact.file_name} p. {fact.page}" if fact.page else fact.file_name


def _asks_about(relation: str, question_words: FrozenSet[str]) -> bool:
    stem = relation.split("_")[0].lower()[:STEM_CHARS]
    return len(stem) == STEM_CHARS and any(
        word.startswith(stem) for word in question_words
    )


def _line(key: Key, rows: List[StoredFact]) -> str:
    subject, relation, target = key
    sources = list(dict.fromkeys(_source(row) for row in rows))
    shown = "; ".join(sources[:MAX_SOURCES_PER_FACT])
    count = f"; stated in {len(rows)} passages" if len(rows) > 1 else ""
    return f"- {subject} | {relation.replace('_', ' ')} | {target} ({shown}{count})"


def facts_block(
    facts: Sequence[StoredFact],
    question: str = "",
    budget: int = FACT_CHAR_BUDGET,
    show_tags: bool = True,
) -> str:
    """One line per distinct connection, nearest names first.

    A busy name has more connections than the budget holds, so the kinds the
    question asks about lead, and one step further the names those reach lead.
    Names the passages mention get their own share, a few lines each.
    The rest follow most-stated first.
    """
    grouped: Dict[Key, List[StoredFact]] = {}
    for fact in facts:
        grouped.setdefault((fact.subject, fact.relation, fact.object), []).append(fact)
    words = frozenset(re.findall(r"[a-z]+", question.lower()))
    asked = {key for key in grouped if _asks_about(key[1], words)}
    from_passages = {key: rows for key, rows in grouped.items() if rows[0].passage_name}
    named = {key: rows for key, rows in grouped.items() if key not in from_passages}
    reached = {
        name
        for key in asked
        if key in named and min(fact.step for fact in named[key]) <= 1
        for name in (key[0], key[2])
    }

    def rank(item):
        key, rows = item
        step = min(fact.step for fact in rows)
        continues = key[0] in reached or key[2] in reached
        return (step, step > 1 and not continues, key not in asked, -len(rows), key)

    ordered = sorted(named.items(), key=rank)
    near = [item for item in ordered if min(f.step for f in item[1]) <= 1]
    further = [item for item in ordered if min(f.step for f in item[1]) > 1]

    near_lines: List[str] = []
    joining = bool(near) and min(f.step for f in near[0][1]) == 0
    after_joining = False
    for key, rows in near:
        line = _line(key, rows)
        if joining and not near_lines:
            line = "These join the names asked about:\n" + line
        elif joining and min(f.step for f in rows) == 1 and not after_joining:
            line = "About one name only:\n" + line
            after_joining = True
        near_lines.append(line)

    by_name: Dict[str, List[Tuple[Key, List[StoredFact]]]] = {}
    for key, rows in sorted(
        from_passages.items(),
        key=lambda item: (
            item[1][0].passage_rank,
            item[0] not in asked,
            -len(item[1]),
            item[0],
        ),
    ):
        by_name.setdefault(rows[0].passage_name, []).append((key, rows))
    # Round robin so each name the passages bring gets its first line before
    # any name gets a second.
    passage_lines = [
        _line(*items[turn])
        for turn in range(MAX_FACTS_PER_PASSAGE_NAME)
        for items in by_name.values()
        if turn < len(items)
    ]
    if passage_lines:
        passage_lines[0] = "About names the passages mention:\n" + passage_lines[0]

    further_lines = [_line(key, rows) for key, rows in further]
    if further_lines:
        further_lines[0] = "One connection further:\n" + further_lines[0]

    lines: List[str] = []
    header = _HEADER.format(cite=_CITE if show_tags else "")
    used = len(header)

    def emit(candidates: List[str], limit: int) -> None:
        nonlocal used
        for line in candidates:
            if used + len(line) > limit:
                return
            used += len(line) + 1
            lines.append(line)

    emit(
        near_lines,
        budget - int(budget * PASSAGE_SHARE) if passage_lines else budget,
    )
    emit(passage_lines, budget)
    emit(further_lines, budget)
    return "\n".join([header, *lines]) if lines else ""
