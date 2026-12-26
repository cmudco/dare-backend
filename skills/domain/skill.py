"""What a skill is, and how one is read from its markdown file."""

import re
from dataclasses import dataclass
from typing import Annotated

import yaml
from pydantic import AliasPath, Field, TypeAdapter, ValidationError
from pydantic.fields import FieldInfo

_SKILL_FILE = re.compile(
    r"---\n(?P<frontmatter>.*?)^---$(?P<text>.*)", flags=re.DOTALL | re.MULTILINE
)


class InvalidSkill(ValueError):
    """A skill file nobody can use; the message names the skill and the problem."""


def _at(*path: str) -> FieldInfo:
    """Where in the file a field is written."""
    return Field(validation_alias=AliasPath("frontmatter", *path))


@dataclass(frozen=True)
class Skill:
    name: Annotated[str, _at("name")]
    description: Annotated[str, _at("description")]
    label: Annotated[str, _at("metadata", "label")]
    icon: Annotated[str, _at("metadata", "icon")]
    hint: Annotated[str, _at("metadata", "hint")]
    order: Annotated[int, _at("metadata", "order")]
    text: Annotated[str, Field(min_length=1)]


_SKILL_FIELDS = TypeAdapter(Skill)


def parse_skill(name: str, document: str) -> Skill:
    """Read the ``SKILL.md`` that lies in the folder ``name``."""
    parts = _SKILL_FILE.fullmatch(document)
    if not parts:
        raise InvalidSkill(f'Skill "{name}" has no frontmatter.')
    try:
        frontmatter = yaml.safe_load(parts["frontmatter"])
        skill = _SKILL_FIELDS.validate_python(
            {"frontmatter": frontmatter, "text": parts["text"].strip()}
        )
    except (yaml.YAMLError, ValidationError) as error:
        raise InvalidSkill(f'Skill "{name}" is not valid: {error}') from error
    if skill.name != name:
        raise InvalidSkill(f'Skill "{name}" calls itself "{skill.name}".')
    return skill
