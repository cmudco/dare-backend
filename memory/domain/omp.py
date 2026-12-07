"""Translate archive rows into Open Memory Protocol memory objects.

OMP is a transfer format, so storage and recall stay as they are and every
field mapping lives in this one module. The target is the editors' draft
v0.6.1 minimal profile, which is not an adopted standard.
"""

import hashlib
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import AbstractSet, Any, Dict, List, Optional, Tuple, Union

from memory.constants import (
    OMP_EXTENSION_PREFIX,
    OMP_FORGET_REASONS,
    OMP_IMPORT_BODY_LIMIT,
    OMP_PROFILE,
    OMP_PROTOCOL_VERSION,
    OMP_TEXT_MEDIA_TYPES,
    OMP_WRITER_ID,
    TOPICS,
    MemoryKind,
    OmpOutcome,
    Sensitivity,
    WriterAction,
)
from memory.domain.guards import inspect_write
from memory.domain.types import MemoryRow

_WRITER_ACTIONS = frozenset(
    {WriterAction.ADD_FACT, WriterAction.ADD_PROCEDURE, WriterAction.SUPERSEDE}
)
_PERSON_CONTRIBUTIONS = {
    WriterAction.EDIT: "edited",
    WriterAction.RELEASE: "approved",
    WriterAction.IMPORT: "imported",
}
CONTRIBUTING_ACTIONS = _WRITER_ACTIONS | frozenset(_PERSON_CONTRIBUTIONS)

_FOLDERS = {MemoryKind.FACT: "facts", MemoryKind.PROCEDURE: "rules"}
# The sentence a memory was learned from, carried as a link to a plain string.
_QUOTE = "quote"
_PROFILE = "profile"


def contributor(action: str, at: str, person: str) -> Dict[str, str]:
    """The provenance entry for one applied ledger action on a memory."""
    if action in _WRITER_ACTIONS:
        return {
            "id": OMP_WRITER_ID,
            "kind": "agent",
            "contribution": "authored",
            "at": at,
        }
    return {
        "id": person,
        "kind": "human",
        "contribution": _PERSON_CONTRIBUTIONS[action],
        "at": at,
    }


def record_memory(
    row: MemoryRow,
    *,
    updated_at: str,
    scope: List[str],
    source_ref: Optional[str],
    provenance: List[Dict[str, str]],
    exported_ids: AbstractSet[str],
) -> Dict[str, Any]:
    """One fact or rule as an interchange memory.

    A missing ``provenance`` means the author is unknown, so it is left out
    when the ledger has nothing rather than filled with a guess.
    """
    links: List[Dict[str, Any]] = []
    if row.replaces:
        link: Dict[str, Any] = {
            "rel": "supersedes",
            "type": "memory",
            "target": row.replaces,
        }
        if row.replaces not in exported_ids:
            link["dangling"] = True
        links.append(link)
    if row.provenance:
        links.append({"rel": "supported_by", "type": _QUOTE, "target": row.provenance})
    if source_ref:
        # The transcript stays in DARE, so a receiver cannot follow this.
        links.append(
            {
                "rel": "supported_by",
                "type": "transcript",
                "target": source_ref,
                "dangling": True,
            }
        )

    tags = [row.kind]
    if row.sensitivity != Sensitivity.NONE:
        tags.append(row.sensitivity)

    return _present(
        {
            "identifier": row.id,
            "rev": _rev(row.id, updated_at, row.text),
            "protocol_version": OMP_PROTOCOL_VERSION,
            "media_type": "text/plain",
            "path": (
                f"{_FOLDERS[row.kind]}/{row.key.replace(':', '/')}" if row.key else None
            ),
            "tags": tags,
            "scope": scope,
            "created_at": row.created_at,
            "updated_at": updated_at,
            "valid_from": _day_start(row.valid_from),
            "valid_until": _day_end(row.valid_until),
            "weight": row.importance,
            "provenance": provenance,
            "links": links,
            **_own(
                state=row.state,
                kind=row.kind,
                key=row.key,
                sensitivity=row.sensitivity,
                confidence=row.confidence,
                reinforced=row.reinforced,
                occurred_at=row.occurred_at,
                pinned_to=row.pinned_to,
                applies_when=row.applies_when,
            ),
            "body": row.text,
        }
    )


_KEPT, _RESHAPED, _STAYS, _ADDED = "kept", "reshaped", "stays", "added"


def field_map(
    row: MemoryRow,
    memory: Dict[str, Any],
    *,
    imported: bool,
    has_embedding: bool,
    updated_at: str,
) -> List[Dict[str, Any]]:
    """How each thing DARE holds about a memory travels in its OMP record.

    One entry per DARE field: the record fields it lands in, and whether it
    is kept, reshaped, or stays here. Record fields with no source in the row
    are listed as added.
    """

    def entry(label, value, targets, how, note):
        return {
            "label": label,
            "value": "" if value is None else str(value),
            "omp": [target for target in targets if target in memory],
            "how": how,
            "note": note,
        }

    in_dare = "No standard field yet, so it travels under DARE's own prefix."
    state = _own_name("state")
    entries = [
        entry("text", row.text, ["body"], _KEPT, "The memory itself, word for word."),
        entry("state", row.state, [state], _KEPT, f"Active or held. {in_dare}"),
    ]
    if imported:
        entries += [
            entry(
                "id",
                row.id,
                ["identifier", "x_omp_origin", "rev"],
                _RESHAPED,
                "DARE keeps its own id and sends the identity its origin gave it.",
            ),
            entry(
                "change log",
                "import, release, edits",
                ["provenance"],
                _RESHAPED,
                "DARE adds its own steps to the list the origin sent.",
            ),
            entry(
                "original record",
                "kept exactly as it arrived",
                sorted(
                    set(memory)
                    - {"body", state, "identifier", "x_omp_origin", "rev", "provenance"}
                ),
                _KEPT,
                "Fields DARE does not use are passed on untouched.",
            ),
        ]
    else:
        folder = _FOLDERS[row.kind]
        candidates = [
            ("id", row.id, ["identifier"], _KEPT, "With the origin, its identity."),
            (
                "kind",
                row.kind,
                ["tags", _own_name("kind")],
                _RESHAPED,
                "A fact or a rule becomes a tag.",
            ),
            (
                "key",
                row.key,
                ["path", _own_name("key")],
                _RESHAPED,
                f"Becomes a folder-style path under {folder}/.",
            ),
            (
                "applies when",
                row.applies_when,
                [_own_name("applies_when")],
                _KEPT,
                in_dare,
            ),
            ("importance", row.importance, ["weight"], _KEPT, "Same number."),
            ("confidence", row.confidence, [_own_name("confidence")], _KEPT, in_dare),
            (
                "times confirmed",
                row.reinforced,
                [_own_name("reinforced")],
                _KEPT,
                in_dare,
            ),
            (
                "sensitivity",
                row.sensitivity,
                ["tags", _own_name("sensitivity")],
                _RESHAPED,
                "A health, safety or third-party label also becomes a tag.",
            ),
            (
                "source sentence",
                row.provenance,
                ["links"],
                _RESHAPED,
                "What you said that it was learned from, as a supporting link.",
            ),
            (
                "source chat",
                "conversation" if row.source_conversation_id else "",
                ["links"],
                _RESHAPED,
                "Sent as a reference only. The chat itself stays in DARE.",
            ),
            (
                "change log",
                "who wrote, edited, approved",
                ["provenance"],
                _RESHAPED,
                "Built from DARE's log of every change to this memory.",
            ),
            ("remembered", row.created_at, ["created_at"], _KEPT, "Same moment."),
            ("updated", updated_at, ["updated_at"], _KEPT, "Same moment."),
            (
                "true from",
                row.valid_from,
                ["valid_from"],
                _RESHAPED,
                "A day becomes a UTC timestamp.",
            ),
            (
                "true until",
                row.valid_until,
                ["valid_until"],
                _RESHAPED,
                "A day becomes a UTC timestamp.",
            ),
            (
                "happened on",
                row.occurred_at,
                [_own_name("occurred_at")],
                _KEPT,
                in_dare,
            ),
            ("pinned to", row.pinned_to, [_own_name("pinned_to")], _KEPT, in_dare),
            (
                "replaces",
                row.replaces,
                ["links"],
                _RESHAPED,
                "The memory it replaced becomes a supersedes link.",
            ),
            (
                "owner",
                "your account",
                ["scope"],
                _RESHAPED,
                "Becomes an opaque id. Your email never leaves.",
            ),
        ]
        entries += [
            entry(*candidate)
            for candidate in candidates
            if candidate[1] not in (None, "") and set(candidate[2]) & set(memory)
        ]
    if has_embedding:
        entries.append(
            entry(
                "search vector",
                "embedding",
                [],
                _STAYS,
                "Stays in DARE. A receiver builds its own.",
            )
        )
    sourced = {target for item in entries for target in item["omp"]}
    entries += [
        entry("", "", [name], _ADDED, "Added so any system can read the record.")
        for name in memory
        if name not in sourced
    ]
    return entries


def forwarded_memory(
    raw: Dict[str, Any],
    *,
    origin: str,
    identifier: str,
    body: str,
    state: str,
    arrived_at: str,
    updated_at: str,
    provenance: List[Dict[str, str]],
) -> Dict[str, Any]:
    """An imported memory on its way out again, under its original identity.

    Everything that arrived is passed on, including fields DARE does not use,
    and its revision id is kept. Text edited here makes a new revision that
    supersedes the one that arrived, and its stale checksum is dropped.
    """
    received = raw.get("rev")
    arrived = (
        received if _label(received) else _rev(identifier, arrived_at, raw["body"])
    )
    memory = {
        **raw,
        "identifier": identifier,
        "x_omp_origin": origin,
        "rev": arrived,
        "body": body,
        _own_name("state"): state,
    }
    if body != raw["body"].strip():
        memory.pop("checksum", None)
        memory["rev"] = _rev(identifier, updated_at, body)
        memory["ancestors"] = [arrived, *raw.get("ancestors", [])]
        memory["links"] = [
            *raw.get("links", []),
            {
                "rel": "supersedes",
                "type": "memory",
                "target": identifier,
                "rev": arrived,
            },
        ]
    memory["provenance"] = [*raw.get("provenance", []), *provenance]
    return memory


def document_memory(
    *,
    identifier: str,
    markdown: str,
    created_at: str,
    updated_at: str,
    scope: List[str],
) -> Dict[str, Any]:
    """The hand-written half of USER.md as one markdown memory.

    Pinned facts travel as their own memories, so they are not repeated here.
    Both the person and, historically, the writer edited this document, so its
    authorship is left unknown.
    """
    return {
        "identifier": identifier,
        "rev": _rev(identifier, updated_at, markdown),
        "protocol_version": OMP_PROTOCOL_VERSION,
        "media_type": "text/markdown",
        "path": "USER.md",
        "tags": ["profile"],
        "scope": scope,
        "created_at": created_at,
        "updated_at": updated_at,
        **_own(kind=_PROFILE),
        "body": markdown,
    }


def tombstone(
    *,
    origin: str,
    exporter: str,
    identifier: str,
    rev: str,
    forgotten_at: str,
    reason: str,
    person: Optional[str],
) -> Dict[str, Any]:
    """A forgotten memory as it travels: when, who and why, never the content.

    Without a ``rev`` the whole memory is retired. ``origin`` is named only
    when another store issued the identifier. ``person`` is left out for a
    forget another store reported, because who did it there is not known here.
    """
    marker = _present(
        {
            "identifier": identifier,
            "rev": rev,
            "origin": origin if origin != exporter else None,
            "forgotten_at": forgotten_at,
            "reason": reason if reason in OMP_FORGET_REASONS else None,
        }
    )
    if person:
        marker["provenance"] = [
            {
                "id": person,
                "kind": "human",
                "contribution": "forgot",
                "at": forgotten_at,
            }
        ]
    return marker


def manifest(
    *,
    origin: str,
    exported_at: str,
    memories: List[Dict[str, Any]],
    withheld: int,
    credentials: int,
    collisions: int,
) -> Dict[str, Any]:
    """The once-per-export header.

    An export that left anything out is a ``selection``, so a receiver never
    reads an absence as a deletion.
    """
    omitted = withheld or credentials or collisions
    result: Dict[str, Any] = {
        "protocol_version": OMP_PROTOCOL_VERSION,
        "profiles": [OMP_PROFILE],
        "origin": origin,
        "exported_at": exported_at,
        "selection": "selection" if omitted else "snapshot",
        "intent": "copy",
        "media_types": sorted({memory["media_type"] for memory in memories}),
    }
    if omitted:
        result[_own_name("omitted")] = {
            "held_or_sensitive": withheld,
            "credentials": credentials,
            "identifier_collisions": collisions,
        }
    return result


def _present(fields: Dict[str, Any]) -> Dict[str, Any]:
    return {key: value for key, value in fields.items() if value not in (None, "", [])}


def _own_name(name: str) -> str:
    return f"{OMP_EXTENSION_PREFIX}{name}"


def _own(**fields: Any) -> Dict[str, Any]:
    """Fields with no standard name, under DARE's prefix."""
    return {_own_name(name): value for name, value in fields.items()}


def _rev(identifier: str, written_at: str, body: str) -> str:
    """An id for one revision: it changes whenever the memory is written again."""
    stamp = f"{identifier}\n{written_at}\n{body}"
    return hashlib.sha256(stamp.encode()).hexdigest()[:16]


def _day_start(day: Optional[str]) -> Optional[str]:
    return f"{day}T00:00:00+00:00" if day else None


def _day_end(day: Optional[str]) -> Optional[str]:
    """A stored end day is inclusive, so the claim stops at the next midnight."""
    if not day:
        return None
    return _day_start((date.fromisoformat(day) + timedelta(days=1)).isoformat())


@dataclass(frozen=True)
class Incoming:
    """One memory from a file, validated and ready to store as held."""

    origin: str
    identifier: str
    rev: str
    kind: str
    key: str
    text: str
    sensitivity: str
    importance: float
    confidence: float
    applies_when: str
    source_sentence: str
    created_at: Optional[datetime]
    occurred_at: Optional[date]
    valid_from: Optional[date]
    valid_until: Optional[date]
    notes: Tuple[str, ...]
    raw: Dict[str, Any]


@dataclass(frozen=True)
class Refusal:
    """One memory from a file that will not be stored, and why."""

    origin: str
    identifier: str
    status: str
    reason: str
    label: str = ""


_KEY = re.compile(r"^[a-z0-9_\-]+(:[a-z0-9_\-]+)*$")
_LIST_FIELDS = ("tags", "scope", "provenance", "links", "ancestors")


def read_memory(raw: Any, manifest_origin: str) -> Union[Incoming, Refusal]:
    """Decide whether one memory object from a file can be stored.

    A file is a set of claims by its origin, so nothing in it raises trust:
    a safety label and a profile pin are not carried over, and the caller
    stores whatever is returned as held.
    """
    if not isinstance(raw, dict):
        return Refusal(manifest_origin, "", OmpOutcome.REJECTED, "Not a memory.")
    identifier = raw.get("identifier")
    origin = raw.get("x_omp_origin", manifest_origin)

    def refuse(
        reason: str, status: str = OmpOutcome.REJECTED, named: bool = True
    ) -> Refusal:
        return Refusal(
            origin if _label(origin) else manifest_origin,
            identifier if _label(identifier) else "",
            status,
            reason,
            receipt_label(raw) if named else "",
        )

    if not _label(identifier) or not _label(origin):
        return refuse("It has no usable identifier.")
    if any(not isinstance(raw.get(field, []), list) for field in _LIST_FIELDS):
        return refuse("Its fields are malformed.")
    media_type = raw.get("media_type")
    if (
        not isinstance(media_type, str)
        or media_type.split(";")[0].strip().lower() not in OMP_TEXT_MEDIA_TYPES
    ):
        return refuse("Only plain text and markdown memories can be imported.")
    if raw.get("stub") or raw.get("body_encoding"):
        return refuse("Its text is not in the file, only a pointer to it.")
    rev = raw.get("rev", "")
    if rev != "" and not _label(rev):
        return refuse("Its revision id is malformed.")

    dare = {
        name[len(OMP_EXTENSION_PREFIX) :]: value
        for name, value in raw.items()
        if name.startswith(OMP_EXTENSION_PREFIX)
    }
    if dare.get("kind") == _PROFILE:
        return refuse(
            "A hand-written profile is not imported. Copy the lines you want.",
            OmpOutcome.OMITTED,
        )

    body = raw.get("body")
    text = body.strip() if isinstance(body, str) else ""
    if not text:
        return refuse("It has no text.")
    if len(text) > OMP_IMPORT_BODY_LIMIT:
        return refuse("It is longer than a memory here can be.")

    offered = dare.get("key")
    key = offered if isinstance(offered, str) and _usable_key(offered) else ""
    is_rule = dare.get("kind") == MemoryKind.PROCEDURE and key.startswith("when:")
    if not is_rule and key.startswith("when:"):
        key = ""
    applies_when = str(dare.get("applies_when") or "")[:300] if is_rule else ""
    source_sentence = next(
        (
            link["target"][:400]
            for link in raw.get("links", [])
            if isinstance(link, dict)
            and link.get("rel") == "supported_by"
            and link.get("type") == _QUOTE
            and isinstance(link.get("target"), str)
        ),
        "",
    )

    policy = inspect_write("\n".join([key, applies_when, text, source_sentence]))
    if policy.credential:
        return refuse("It contains a credential.", named=False)
    if policy.override:
        return refuse("It tries to override instructions.", named=False)

    notes = []
    sensitivity = dare.get("sensitivity")
    if sensitivity == Sensitivity.SAFETY:
        notes.append("Its safety label was not carried over.")
    if sensitivity not in (Sensitivity.HEALTH, Sensitivity.THIRD_PARTY):
        sensitivity = Sensitivity.NONE
    if dare.get("pinned_to"):
        notes.append("It is no longer pinned to the profile.")

    return Incoming(
        origin=origin,
        identifier=identifier,
        rev=rev,
        kind=MemoryKind.PROCEDURE if is_rule else MemoryKind.FACT,
        key=key,
        text=text,
        sensitivity=sensitivity,
        # A weight only orders memories from one store, so it is used only
        # when that store shares DARE's scale.
        importance=_unit(raw.get("weight"), 0.5) if dare else 0.5,
        confidence=_unit(dare.get("confidence"), 0.9),
        applies_when=applies_when,
        source_sentence=source_sentence,
        created_at=_moment(raw.get("created_at")),
        occurred_at=_day(dare.get("occurred_at")),
        valid_from=_day(raw.get("valid_from")),
        valid_until=_last_day(raw.get("valid_until")),
        notes=tuple(notes),
        raw=raw,
    )


@dataclass(frozen=True)
class Forgotten:
    """A file's forget marker. An empty ``rev`` retires the whole memory."""

    origin: str
    identifier: str
    rev: str
    forgotten_at: Optional[datetime]
    reason: str


def receipt_label(raw: Dict[str, Any]) -> str:
    """A short name for a memory in a receipt: its title, its path, or how it starts.

    Never used for a memory refused for what it contains, or for a forgotten
    one, so a receipt cannot keep what was turned away.
    """
    for field in ("title", "path", "body"):
        value = raw.get(field)
        if isinstance(value, str) and value.strip():
            return " ".join(value.split())[:80]
    return ""


def read_tombstone(raw: Any, manifest_origin: str) -> Optional[Forgotten]:
    """A file's forget marker, if well formed."""
    if not isinstance(raw, dict):
        return None
    origin = raw.get("origin", manifest_origin)
    identifier, rev = raw.get("identifier"), raw.get("rev", "")
    if not _label(origin) or not _label(identifier):
        return None
    if rev != "" and not _label(rev):
        return None
    reason = raw.get("reason")
    return Forgotten(
        origin=origin,
        identifier=identifier,
        rev=rev,
        forgotten_at=_moment(raw.get("forgotten_at")),
        reason=reason[:255] if isinstance(reason, str) else "",
    )


def _label(value: Any) -> bool:
    return isinstance(value, str) and 0 < len(value.strip()) and len(value) <= 255


def _usable_key(key: str) -> bool:
    if len(key) > 255 or not _KEY.match(key):
        return False
    topic = key.split(":")[0]
    return topic in TOPICS or (topic == "when" and ":" in key)


def _unit(value: Any, fallback: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return fallback
    return min(1.0, max(0.0, float(value)))


def _moment(value: Any) -> Optional[datetime]:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _day(value: Any) -> Optional[date]:
    moment = _moment(value)
    return moment.astimezone(timezone.utc).date() if moment else None


def _last_day(value: Any) -> Optional[date]:
    """The inverse of :func:`_day_end`: the last day a claim still held."""
    moment = _moment(value)
    if moment is None:
        return None
    return (moment.astimezone(timezone.utc) - timedelta(microseconds=1)).date()


def identity_map(manifest: Dict[str, Any]) -> Dict[str, Tuple[str, str]]:
    """Original identities for memories a sender had to rename.

    When one export carries the same identifier from two origins, the sender
    renames them and lists the originals in ``x_omp_identity_map``. This is a
    convention from the Cloudflare example, not adopted protocol text.
    """
    originals: Dict[str, Tuple[str, str]] = {}
    listed = manifest.get("x_omp_identity_map")
    for item in listed if isinstance(listed, list) else []:
        if (
            isinstance(item, dict)
            and _label(item.get("exported_identifier"))
            and _label(item.get("origin"))
            and _label(item.get("identifier"))
        ):
            originals[item["exported_identifier"]] = (
                item["origin"],
                item["identifier"],
            )
    return originals
