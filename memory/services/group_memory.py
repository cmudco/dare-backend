"""Share a person's memory with their group once the group's owner approves it.

A group is the person's ``access_code_group`` and every read derives it from
their membership right now, so leaving a group ends access at once.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import List, Optional, Sequence

from django.db import connection, transaction
from django.db.models import Count, Q, QuerySet
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from pgvector.django import CosineDistance

from feature_flags.constants import ENABLE_GROUP_MEMORY
from feature_flags.services import is_flag_enabled_for_user
from memory.constants import (
    GROUP_DECLINE_REASON_MAX,
    GROUP_RELEVANCE_FLOORS,
    GROUP_SHORTLIST_LIMIT,
    GROUP_TOP_K,
    GroupMemoryDecision,
    GroupMemoryProposalStatus,
    MemoryKind,
)
from memory.domain.group_sharing import ShareRefusal, is_stale, share_refusal
from memory.models import GroupMemory, GroupMemoryProposal, MemoryRecord
from memory.services.api_service import MemoryConflict, MemoryInvalid, MemoryNotFound
from memory.services.items import BEHAVIOR, KNOWLEDGE, behavior_content
from notifications.constants import NotificationCategory
from notifications.models import Notification
from users.models import AccessCodeGroup

_REFUSALS = {
    ShareRefusal.NOT_ACTIVE: gettext_lazy(
        "Only a current memory can be shared. This one is held or no longer current."
    ),
    ShareRefusal.SENSITIVE: gettext_lazy(
        "Health, safety and third-party memories cannot be shared with a group."
    ),
    ShareRefusal.CREDENTIAL: gettext_lazy(
        "A memory that looks like a credential cannot be shared."
    ),
    ShareRefusal.OVERRIDE: gettext_lazy(
        "A memory that tries to change the assistant's instructions cannot be shared."
    ),
}


@dataclass(frozen=True)
class GroupSummary:
    id: int
    name: str
    member_count: int


@dataclass(frozen=True)
class SharedItem:
    id: int
    content: str
    memory_type: str
    contributed_by: str
    approved_by: str
    approved_at: datetime
    mine: bool


@dataclass(frozen=True)
class PendingItem:
    id: int
    content: str
    memory_type: str
    proposed_by: str
    created_at: datetime
    changed_since: bool
    readers: int


@dataclass(frozen=True)
class MemberShared:
    group: Optional[GroupSummary]
    memories: List[SharedItem]


@dataclass(frozen=True)
class GroupReview:
    group: GroupSummary
    pending: List[PendingItem]
    memories: List[SharedItem]


def is_enabled(user) -> bool:
    return is_flag_enabled_for_user(user, ENABLE_GROUP_MEMORY)


def group_name(group: AccessCodeGroup) -> str:
    """The label owners and members already know the group by."""
    return group.access_code


def _groups(**scope) -> QuerySet[AccessCodeGroup]:
    return AccessCodeGroup.objects.filter(is_active=True, **scope).annotate(
        member_count=Count(
            "users", filter=Q(users__is_active=True, users__is_deleted=False)
        )
    )


def _member_group(user) -> Optional[AccessCodeGroup]:
    if user.access_code_group_id is None:
        return None
    return _groups(pk=user.access_code_group_id).first()


def _summary(group: AccessCodeGroup) -> GroupSummary:
    return GroupSummary(
        id=group.id, name=group_name(group), member_count=group.member_count
    )


def _display_name(user) -> str:
    if user is None:
        return ""
    return user.get_full_name() or user.email


def _memory_type(kind: str) -> str:
    return BEHAVIOR if kind == MemoryKind.PROCEDURE else KNOWLEDGE


def _statement(record: MemoryRecord) -> str:
    """The memory as its owner reads it: a rule keeps its trigger."""
    if record.kind == MemoryKind.PROCEDURE:
        return behavior_content(record.key, record.text)
    return record.text


def _is_stale(proposal: GroupMemoryProposal) -> bool:
    record = proposal.record
    return is_stale(
        proposed_text=proposal.text,
        current_text=_statement(record),
        current_state=record.state,
        current_sensitivity=record.sensitivity,
        proposer_in_group=(
            proposal.proposed_by.access_code_group_id == proposal.group_id
        ),
    )


def _notify(user, title: str, message: str) -> None:
    # Never the memory's wording: a notification outlives a forgotten memory.
    Notification.objects.create(
        user=user, title=title, message=message, category=NotificationCategory.INFO
    )


def _unshare(memories: QuerySet[GroupMemory]) -> None:
    """Take shared copies back, so accepted always means shared right now."""
    GroupMemoryProposal.objects.filter(shared_memory__in=memories).update(
        status=GroupMemoryProposalStatus.WITHDRAWN, updated_at=timezone.now()
    )
    memories.delete()


def _share(proposal: GroupMemoryProposal, approver, now: datetime) -> None:
    """Copy the approved wording to the group, replacing an earlier copy."""
    _unshare(
        GroupMemory.objects.filter(
            proposal__record_id=proposal.record_id, group_id=proposal.group_id
        )
    )
    GroupMemory.objects.create(
        group_id=proposal.group_id,
        proposal=proposal,
        kind=proposal.kind,
        text=proposal.text,
        embedding=proposal.record.embedding,
        contributed_by_id=proposal.proposed_by_id,
        approved_by=approver,
        approved_at=now,
    )


def propose(user, record_id) -> GroupMemoryProposal:
    """Offer one of the person's own memories to their group."""
    with transaction.atomic():
        # The lock holds the wording still until the snapshot is stored.
        record = (
            MemoryRecord.visible(user).select_for_update().filter(pk=record_id).first()
        )
        if record is None:
            raise MemoryNotFound
        group = _member_group(user)
        if group is None:
            raise MemoryInvalid(_("You are not in a group to share with."))
        if group.group_owner_id is None:
            raise MemoryInvalid(_("Your group has no owner to approve this."))

        text = _statement(record)
        refusal = share_refusal(record.state, record.sensitivity, text)
        if refusal is not None:
            raise MemoryInvalid(_REFUSALS[refusal])

        pending = GroupMemoryProposal.objects.filter(
            record=record, group=group, status=GroupMemoryProposalStatus.PROPOSED
        ).first()
        if pending is not None:
            if pending.text == text:
                return pending
            # The owner may be looking at the old wording, so it keeps its id
            # and closes; the new wording is a new proposal.
            pending.status = GroupMemoryProposalStatus.WITHDRAWN
            pending.save(update_fields=["status", "updated_at"])

        proposal = GroupMemoryProposal(
            group=group, proposed_by=user, record=record, kind=record.kind, text=text
        )
        if group.group_owner_id == user.id:
            now = timezone.now()
            proposal.status = GroupMemoryProposalStatus.ACCEPTED
            proposal.decided_by = user
            proposal.decided_at = now
            proposal.save()
            _share(proposal, user, now)
        else:
            proposal.save()
            _notify(
                group.group_owner,
                _("A memory is waiting for your approval"),
                _("%(person)s wants to share a memory with %(group)s.")
                % {"person": _display_name(user), "group": group_name(group)},
            )
    return proposal


def decide(
    user, proposal_id: int, decision: str, reason: str = ""
) -> GroupMemoryProposal:
    """The group's owner approves or declines one proposal."""
    if len(reason) > GROUP_DECLINE_REASON_MAX:
        raise MemoryInvalid(
            _("Keep the reason to %(limit)s characters or fewer.")
            % {"limit": GROUP_DECLINE_REASON_MAX}
        )
    with transaction.atomic():
        proposal = (
            GroupMemoryProposal.objects.select_for_update(of=("self",))
            .select_related("group", "proposed_by")
            .filter(pk=proposal_id, group__group_owner=user, group__is_active=True)
            .first()
        )
        if proposal is None:
            raise MemoryNotFound
        if proposal.status != GroupMemoryProposalStatus.PROPOSED:
            raise MemoryConflict(_("This has already been decided."))

        now = timezone.now()
        group = {"group": group_name(proposal.group)}
        title = _("Your memory was not shared with %(group)s") % group
        if decision == GroupMemoryDecision.REJECT:
            proposal.status = GroupMemoryProposalStatus.REJECTED
            proposal.reason = reason
            message = reason or _("The group's owner declined it.")
        else:
            # Locked so the wording cannot change between the check and the copy.
            proposal.record = MemoryRecord.objects.select_for_update().get(
                pk=proposal.record_id
            )
            if _is_stale(proposal):
                proposal.status = GroupMemoryProposalStatus.STALE
                message = _(
                    "It changed after you shared it, so nothing was shared. "
                    "Share it again to send it as it is now."
                )
            else:
                proposal.status = GroupMemoryProposalStatus.ACCEPTED
                _share(proposal, user, now)
                title = _("Your memory was shared with %(group)s") % group
                message = _("The group's owner approved it. Members can now read it.")
        proposal.decided_by = user
        proposal.decided_at = now
        proposal.save(
            update_fields=["status", "reason", "decided_by", "decided_at", "updated_at"]
        )
        _notify(proposal.proposed_by, title, message)
    return proposal


def withdraw(user, proposal_id: int) -> GroupMemoryProposal:
    """The proposer cancels their own proposal before it is decided."""
    with transaction.atomic():
        proposal = (
            GroupMemoryProposal.objects.select_for_update(of=("self",))
            .select_related("group")
            .filter(pk=proposal_id, proposed_by=user)
            .first()
        )
        if proposal is None:
            raise MemoryNotFound
        if proposal.status != GroupMemoryProposalStatus.PROPOSED:
            raise MemoryConflict(_("This is no longer waiting for approval."))
        proposal.status = GroupMemoryProposalStatus.WITHDRAWN
        proposal.save(update_fields=["status", "updated_at"])
    return proposal


def remove_shared(user, group_memory_id: int) -> None:
    """The group's owner or the contributor takes a shared memory back.

    The personal memory is untouched.
    """
    with transaction.atomic():
        memories = GroupMemory.objects.filter(pk=group_memory_id).filter(
            Q(group__group_owner=user) | Q(contributed_by=user)
        )
        if not memories.exists():
            raise MemoryNotFound
        _unshare(memories)


def _shared_items(group: AccessCodeGroup, viewer) -> List[SharedItem]:
    memories = (
        GroupMemory.objects.filter(group=group)
        .select_related("contributed_by", "approved_by")
        .order_by("-approved_at", "-id")
    )
    return [
        SharedItem(
            id=memory.id,
            content=memory.text,
            memory_type=_memory_type(memory.kind),
            contributed_by=_display_name(memory.contributed_by),
            approved_by=_display_name(memory.approved_by),
            approved_at=memory.approved_at,
            mine=memory.contributed_by_id == viewer.id,
        )
        for memory in memories
    ]


def shared_for_member(user) -> MemberShared:
    """What the person's current group shares with them."""
    group = _member_group(user)
    if group is None:
        return MemberShared(group=None, memories=[])
    return MemberShared(group=_summary(group), memories=_shared_items(group, user))


def my_proposals(user) -> List[GroupMemoryProposal]:
    return list(
        GroupMemoryProposal.objects.filter(proposed_by=user)
        .select_related("group")
        .order_by("-created_at", "-id")
    )


def review(user) -> List[GroupReview]:
    """For each group the person owns: what awaits them and what is shared."""
    reviews = []
    for group in _groups(group_owner=user).order_by("access_code"):
        pending = (
            GroupMemoryProposal.objects.filter(
                group=group, status=GroupMemoryProposalStatus.PROPOSED
            )
            .select_related("record", "proposed_by")
            .order_by("created_at", "id")
        )
        reviews.append(
            GroupReview(
                group=_summary(group),
                pending=[
                    PendingItem(
                        id=proposal.id,
                        content=proposal.text,
                        memory_type=_memory_type(proposal.kind),
                        proposed_by=_display_name(proposal.proposed_by),
                        created_at=proposal.created_at,
                        changed_since=_is_stale(proposal),
                        readers=group.member_count,
                    )
                    for proposal in pending
                ],
                memories=_shared_items(group, user),
            )
        )
    return reviews


def relevant_for_chat(user, query_vector: Optional[Sequence[float]]) -> List[str]:
    """The group's shared memories closest in meaning to this turn's question.

    The person's own contributions are left out: those are already theirs.
    """
    if (
        query_vector is None
        or user.access_code_group_id is None
        or connection.vendor != "postgresql"
        or not is_enabled(user)
    ):
        return []

    nearest = (
        GroupMemory.objects.filter(
            group_id=user.access_code_group_id,
            group__is_active=True,
            embedding__isnull=False,
        )
        .exclude(contributed_by=user)
        .annotate(distance=CosineDistance("embedding", list(query_vector)))
        .order_by("distance")[:GROUP_SHORTLIST_LIMIT]
    )
    relevant = [
        memory.text
        for memory in nearest
        if 1 - memory.distance >= GROUP_RELEVANCE_FLOORS[memory.kind]
    ]
    return relevant[:GROUP_TOP_K]
