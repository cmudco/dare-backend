"""A folder of skills, each in ``<name>/SKILL.md``, read once per process."""

from collections.abc import Mapping
from functools import cache
from operator import attrgetter
from pathlib import Path
from typing import Any

from skills.domain.skill import Skill, parse_skill

LIBRARY = Path(__file__).resolve().parents[1] / "library"

_NOTE = """\
You can make things with skills. Before making something, call use_skill with \
its name. Call numbers from memory approximate and made-up ones examples, in the thing \
and in your reply. Skills:
{skills}"""

MAKE_MENU_NOTE = (
    "DARE can make visuals, pages, slides (PowerPoint) and documents (Word), but only "
    "when the user picks one in the Make menu of the message box: when they ask for one, "
    "tell them so, and do not say that it cannot be done or write its code in your reply, "
    "unless the code itself is what they want."
)


def list_skills(folder: Path = LIBRARY) -> tuple[Skill, ...]:
    return tuple(_read_folder(folder).values())


def get_skill(name: str, folder: Path = LIBRARY) -> Skill:
    """Raises ``KeyError`` when the folder has no skill of that name."""
    return _read_folder(folder)[name]


def has_skill(name: Any) -> bool:
    """For a name from outside, which may be anything."""
    return name in [skill.name for skill in list_skills()]


def skills_note(folder: Path = LIBRARY) -> str:
    """What a model is told when it can make things, also beside a picked skill."""
    lines = [f"- {skill.name}: {skill.description}" for skill in list_skills(folder)]
    return _NOTE.format(skills="\n".join(lines))


@cache
def _read_folder(folder: Path) -> Mapping[str, Skill]:
    # Strict, because glob finds nothing in a missing folder and stays quiet.
    skills = [
        parse_skill(file.parent.name, file.read_text(encoding="utf-8"))
        for file in folder.resolve(strict=True).glob("*/SKILL.md")
    ]
    return {skill.name: skill for skill in sorted(skills, key=attrgetter("order"))}
