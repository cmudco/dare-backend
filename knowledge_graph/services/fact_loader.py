"""Loads the stored connections around the names a question asks about."""

from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from core.services.rag.facts import StoredFact
from files.models import DocumentEntity
from knowledge_graph.constants import LINKING_EXCLUDED_KINDS
from knowledge_graph.models import ClusterAlias, EntityCluster, EntityRelation
from knowledge_graph.services.walk_loader import match_names

# A passage names a dozen people; the first few, in passage order, are enough.
MAX_PASSAGE_NAMES = 8


def load_facts(
    user_id: Optional[int],
    file_ids: Sequence[int],
    graph_ids: Sequence[int],
    names: Iterable[str],
    passages: Sequence[Tuple[str, int]] = (),
) -> List[StoredFact]:
    """Connections of the named entities in the picked graphs, then of those they reach.

    ``passages`` are the retrieved (file id, chunk index) pairs, best first. A
    name they mention but the question does not, such as the investigator a
    passage introduces, brings its own connections so the chain can continue.
    """
    rows = list(
        EntityRelation.objects.filter(
            graph__user_id=user_id, graph_id__in=graph_ids, file_id__in=file_ids
        )
        .values_list(
            "chunk_id",
            "subject_id",
            "label__name",
            "object_id",
            "file__name",
            "chunk__page_start",
        )
        .order_by("id")
    )
    connected = {row[1] for row in rows} | {row[3] for row in rows}
    named = set(match_names(user_id, names, connected).values())
    mentioned = [
        entity
        for entity in _passage_entities(user_id, passages)
        if entity in connected and entity not in named
    ][:MAX_PASSAGE_NAMES]
    if not named and not mentioned:
        return []
    near = set(named)
    reached_from: Dict[int, Set[int]] = {}
    for _, subject, _, target, _, _ in rows:
        if subject in named or target in named:
            near.update((subject, target))
        if subject in named:
            reached_from.setdefault(target, set()).add(subject)
        if target in named:
            reached_from.setdefault(subject, set()).add(target)
    shared = {entity for entity, origins in reached_from.items() if len(origins) > 1}

    def step(subject: int, target: int) -> int:
        if subject in named and target in named:
            return 0
        if (subject in named and target in shared) or (
            target in named and subject in shared
        ):
            return 0
        return 1 if subject in named or target in named else 2

    def about(subject: int, target: int) -> Optional[int]:
        """The passage name a connection belongs to, unless it touches a named one."""
        if subject in named or target in named:
            return None
        return next((e for e in mentioned if e in (subject, target)), None)

    keep = near | set(mentioned)
    # Two graphs over the same file both store the passage's connection.
    kept = list(dict.fromkeys(row for row in rows if row[1] in keep or row[3] in keep))
    labels = dict(
        EntityCluster.objects.filter(
            user_id=user_id,
            id__in={row[1] for row in kept} | {row[3] for row in kept},
        ).values_list("id", "label")
    )
    facts = []
    for _, subject, relation, target, file_name, page in kept:
        passage_entity = about(subject, target)
        facts.append(
            StoredFact(
                subject=labels[subject],
                relation=relation,
                object=labels[target],
                file_name=file_name or "",
                page=page,
                step=step(subject, target),
                passage_name=(
                    labels[passage_entity] if passage_entity is not None else ""
                ),
                passage_rank=(
                    mentioned.index(passage_entity) if passage_entity is not None else 0
                ),
            )
        )
    return facts


def _passage_entities(
    user_id: Optional[int], passages: Sequence[Tuple[str, int]]
) -> List[int]:
    """Entities the passages mention, best passage first, most-mentioned first."""
    rank = {(int(file_id), index): i for i, (file_id, index) in enumerate(passages)}
    if not rank:
        return []
    rows = (
        DocumentEntity.objects.filter(
            file__user_id=user_id,
            file_id__in={file_id for file_id, _ in rank},
            chunk__chunk_index__in={index for _, index in rank},
        )
        .exclude(kind__in=LINKING_EXCLUDED_KINDS)
        .values_list("file_id", "chunk__chunk_index", "key", "mentions")
    )
    ordered = sorted(
        (rank[(file_id, index)], -mentions, key)
        for file_id, index, key, mentions in rows
        if (file_id, index) in rank
    )
    clusters = dict(
        ClusterAlias.objects.filter(
            user_id=user_id, key__in={key for _, _, key in ordered}
        ).values_list("key", "cluster_id")
    )
    return list(
        dict.fromkeys(clusters[key] for _, _, key in ordered if key in clusters)
    )
