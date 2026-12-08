"""The layered memory store.

Three tables, mirroring the reference prototype's schema:

- ``MemoryRecord`` — facts and rules, one archive. Qualified keys, supersession
  chains, two timelines, and the embedding live on the row.
- ``MemoryLedgerEntry`` — every write decision, including refusals. A memory
  system you cannot audit is just a text file that grows.
- ``UserMemoryDocument`` — USER.md, one short markdown document per user,
  always injected, never searched.

The transcript layer deliberately has no table here: it is the existing
``conversations.Message`` rows, searched word-for-word by the
``search_sessions`` tool.
"""

import uuid

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _
from pgvector.django import VectorField

from common.managers import ActiveObjectsManager
from common.models import BaseModel
from memory.constants import (
    ACTIVE_BACKFILL_STATUSES,
    EMBED_DIMS,
    GroupMemoryProposalStatus,
    MemoryBackfillStatus,
    MemoryKind,
    MemoryState,
    Sensitivity,
    WriterAction,
)


class MemoryRecord(BaseModel):
    """One fact or rule in the archive.

    ``state`` is the system's lifecycle (retired by a newer fact, gated for
    privacy). Forgetting is not a state: it erases the row and leaves a
    :class:`MemoryTombstone`. Use :meth:`usable` rather than filtering on the
    bare string "active" — the overlap with ``active_objects``' ``is_active``
    naming is a standing hazard, so the state filter should never appear bare
    at a call site.
    """

    # UUID rather than the project's BigAutoField default: the prototype's ids
    # are strings, ledger rows reference them, and the FE types `id: string`.
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="memory_records",
        help_text=_("The person this memory is about. Never cross-user."),
    )
    kind = models.CharField(
        max_length=16,
        choices=MemoryKind.choices,
        help_text=_("A fact about the person, or a rule for a situation."),
    )
    key = models.CharField(
        max_length=255,
        default="",
        blank=True,
        help_text=_(
            "Qualified topic key. Two rows of one kind sharing a key cannot "
            "both be true — that collision is what turns 'I moved' into a "
            "retirement instead of a contradiction."
        ),
    )
    text = models.TextField(help_text=_("The statement, third person, standalone."))
    state = models.CharField(
        max_length=16,
        choices=MemoryState.choices,
        default=MemoryState.ACTIVE,
        help_text=_("active / superseded / held. Retire, never delete."),
    )
    sensitivity = models.CharField(
        max_length=16,
        choices=Sensitivity.choices,
        default=Sensitivity.NONE,
        help_text=_("health is gated (held); safety is never gated."),
    )
    source_conversation = models.ForeignKey(
        "conversations.Conversation",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="memory_records",
        help_text=_(
            "Where this was learned. Losing the conversation keeps the memory."
        ),
    )
    source_message = models.ForeignKey(
        "conversations.Message",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="memory_records",
        help_text=_("The user message this was extracted from."),
    )
    # Two timelines: created_at (from TimeStampMixin) is when we FOUND OUT;
    # valid_from/valid_until are when it was true in the world. They come
    # apart the moment someone says "I moved last month".
    occurred_at = models.DateField(null=True, blank=True)
    valid_from = models.DateField(null=True, blank=True)
    valid_until = models.DateField(
        null=True,
        blank=True,
        help_text=_(
            "A stated end date, or the day a replacement arrived. Null on "
            "slot topics (location, occupation...) — those get replaced, "
            "never expire."
        ),
    )
    superseded_by = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    replaces = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    importance = models.FloatField(default=0.5)
    confidence = models.FloatField(default=0.9)
    provenance = models.TextField(
        default="",
        blank=True,
        help_text=_("The sentence this came from, so the work can be checked."),
    )
    reinforced = models.PositiveIntegerField(
        default=0,
        help_text=_(
            "How many times the person restated it verbatim — the only "
            "durability signal there is; consolidation promotes on it."
        ),
    )
    applies_when = models.CharField(
        max_length=300,
        blank=True,
        default="",
        help_text=_(
            "For a rule: the situations it fires in, written out. This is what "
            "the rule is embedded as, because a trigger key plus a four-word "
            "imperative has almost no semantic surface — measured, "
            "'when:reviewing-code Be blunt' scored 0.17 against 'here is my "
            "function, take a look' and lost to an unrelated SQL rule at 0.28. "
            "Described properly the same rule scores 0.35 and wins."
        ),
    )
    pinned_to = models.CharField(
        max_length=40,
        blank=True,
        default="",
        help_text=_(
            "USER.md heading this fact is shown under, or empty. USER.md is a "
            "VIEW of the facts pinned into it, never a second copy: the row "
            "keeps the key, the dates and the supersession, and the document "
            "renders from whatever is pinned. So a pinned fact still retires "
            "itself when a newer one arrives, and the profile follows without "
            "anyone editing markdown."
        ),
    )
    # Storage plus stage-2 scoring only: stage 1 narrows by SQL indexes, then
    # ~50 vectors are scored in Python. No ANN index needed at per-user scale;
    # adding one later is a single additive CREATE INDEX.
    embedding = VectorField(dimensions=EMBED_DIMS, null=True, blank=True)

    objects = models.Manager()
    active_objects = ActiveObjectsManager()

    class Meta:
        indexes = [
            # The collision seek: "does anything already claim this key?" must
            # be one indexed lookup, not a scan.
            models.Index(
                fields=["user", "kind", "key", "state"], name="memrec_collision_idx"
            ),
            models.Index(
                fields=["user", "state", "-importance"], name="memrec_importance_idx"
            ),
            models.Index(
                fields=["user", "state", "-created_at"], name="memrec_recent_idx"
            ),
        ]

    def __str__(self):
        return f"[{self.kind}:{self.state}] {self.key} · {self.text[:60]}"

    @classmethod
    def usable(cls, user):
        """Rows retrieval may see: not user-deleted, and live in the state
        machine. Held and superseded rows are excluded here and added back
        explicitly by the callers that mean it."""
        return cls.active_objects.filter(user=user, state=MemoryState.ACTIVE)

    @classmethod
    def visible(cls, user):
        """Rows the user may see in the UI: everything they have not deleted."""
        return cls.active_objects.filter(user=user)


class MemoryLedgerEntry(BaseModel):
    """One write-path decision, applied or refused.

    Append-only. ``source_message`` doubles as the writer job's idempotency
    key: a ledger row for a message means that turn was fully ingested.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="memory_ledger_entries",
    )
    action = models.CharField(
        max_length=32,
        choices=WriterAction.choices,
        help_text=_("What the application actually did."),
    )
    proposed_action = models.CharField(
        max_length=32,
        choices=WriterAction.choices,
        help_text=_("What the model asked for. Divergence is the audit trail."),
    )
    reason = models.TextField(default="", blank=True)
    note = models.TextField(
        null=True,
        blank=True,
        help_text=_("The rule that fired, in words a person can read."),
    )
    applied = models.BooleanField(default=False)
    record = models.ForeignKey(
        MemoryRecord,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="ledger_entries",
    )
    detail = models.TextField(default="", blank=True)
    source_text = models.TextField(
        default="",
        blank=True,
        help_text=_("The user message that caused this decision."),
    )
    source_message = models.ForeignKey(
        "conversations.Message",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="memory_ledger_entries",
    )
    proposal = models.JSONField(
        null=True,
        blank=True,
        help_text=_("The model's raw decision, pre-rules, for checking the work."),
    )

    objects = models.Manager()
    active_objects = ActiveObjectsManager()

    class Meta:
        indexes = [
            models.Index(fields=["user", "-created_at"], name="memledger_scope_idx"),
        ]
        verbose_name_plural = "memory ledger entries"

    def __str__(self):
        flag = "applied" if self.applied else "refused"
        return f"{self.action} ({flag}) · {self.detail[:60]}"


class UserMemoryDocument(BaseModel):
    """USER.md — the always-injected profile document, one per user.

    A markdown TextField rather than a file store (the ``ResearcherProfile``
    precedent): being hand-editable through the API is the point, and the
    normalizer in memory.domain.user_doc is the single gate both machine and
    human writes pass through. The token budget is always derived, never
    stored.
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="memory_document",
    )
    content = models.TextField(default="", blank=True)

    objects = models.Manager()
    active_objects = ActiveObjectsManager()

    def __str__(self):
        return f"USER.md for user {self.user_id}"


class MemoryStoreOrigin(BaseModel):
    """This deployment's identity in memory exchanges, generated once.

    An exported memory is globally identified by this id plus its own, so two
    deployments never collide and a re-import can be recognised.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    singleton = models.BooleanField(
        default=True,
        unique=True,
        editable=False,
        help_text=_("Always true; the unique constraint keeps this to one row."),
    )

    objects = models.Manager()
    active_objects = ActiveObjectsManager()

    def __str__(self):
        return self.label

    @property
    def label(self) -> str:
        return f"dare:{self.id}"

    @classmethod
    def current(cls) -> "MemoryStoreOrigin":
        origin, _ = cls.objects.get_or_create(singleton=True)
        return origin


class MemoryTombstone(BaseModel):
    """A forgotten memory: when, who and why, never what.

    Keyed the way an exchange identifies a memory, by the store that issued
    the identifier plus the identifier, so an older copy can be recognised and
    refused instead of bringing the content back.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="memory_tombstones",
        help_text=_("The person who forgot the memory."),
    )
    origin = models.CharField(
        max_length=255,
        help_text=_("The store that issued the identifier."),
    )
    identifier = models.CharField(
        max_length=255,
        help_text=_("The forgotten memory's identifier in that store."),
    )
    rev = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text=_("The forgotten revision; empty for the whole memory."),
    )
    forgotten_at = models.DateTimeField(
        help_text=_("When the memory was forgotten."),
    )
    reason = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text=_("Why it was forgotten, in words a person can read."),
    )
    import_run = models.ForeignKey(
        "MemoryImportRun",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="tombstones",
        help_text=_(
            "Set when a file reported the forget; empty when it happened here."
        ),
    )

    objects = models.Manager()
    active_objects = ActiveObjectsManager()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "origin", "identifier", "rev"],
                name="one_tombstone_per_forgotten_memory",
            ),
        ]

    def __str__(self):
        return f"Tombstone for {self.origin} {self.identifier} {self.rev}".rstrip()


class MemoryImportRun(BaseModel):
    """One Open Memory Protocol import and its receipt."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="memory_import_runs",
        help_text=_("The person who imported the file."),
    )
    origin = models.CharField(
        max_length=255,
        help_text=_("The store the file says it was exported from."),
    )
    entries = models.JSONField(
        default=list,
        help_text=_(
            "The receipt: one outcome per memory and tombstone in the file. "
            "Refused content is never copied here."
        ),
    )

    objects = models.Manager()
    active_objects = ActiveObjectsManager()

    class Meta:
        indexes = [
            models.Index(fields=["user", "-created_at"], name="memimport_user_idx"),
        ]

    def __str__(self):
        return f"Memory import for user {self.user_id} from {self.origin}"


class MemoryImportedRecord(BaseModel):
    """Where an imported memory came from, and exactly what arrived.

    The memory keeps the identity its origin gave it, so importing the same
    file twice changes nothing and a later export can name the original. The
    received object is kept whole so fields DARE does not use survive.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="memory_imported_records",
    )
    record = models.OneToOneField(
        MemoryRecord,
        on_delete=models.CASCADE,
        related_name="imported",
        help_text=_("The local memory this became."),
    )
    import_run = models.ForeignKey(
        MemoryImportRun,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="records",
    )
    origin = models.CharField(
        max_length=255, help_text=_("The store that issued the identifier.")
    )
    identifier = models.CharField(
        max_length=255, help_text=_("The memory's identifier in that store.")
    )
    raw = models.JSONField(help_text=_("The memory object as it was received."))

    objects = models.Manager()
    active_objects = ActiveObjectsManager()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "origin", "identifier"],
                name="one_local_copy_per_imported_memory",
            ),
        ]

    def __str__(self):
        return f"Imported {self.origin} {self.identifier}"


class MemoryBackfillRun(BaseModel):
    """Progress for one user-requested pass over historical conversations."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="memory_backfill_runs",
        help_text=_("The owner whose historical conversations are being reviewed."),
    )
    status = models.CharField(
        max_length=16,
        choices=MemoryBackfillStatus.choices,
        default=MemoryBackfillStatus.QUEUED,
        help_text=_("The lifecycle state of this historical memory build."),
    )
    cutoff_message_id = models.PositiveBigIntegerField(
        default=0,
        help_text=_("The newest assistant message included in this immutable run."),
    )
    since = models.DateField(
        null=True,
        blank=True,
        help_text=_("Optional inclusive start date for historical chat turns."),
    )
    until = models.DateField(
        null=True,
        blank=True,
        help_text=_("Optional inclusive end date for historical chat turns."),
    )
    total_turns = models.PositiveIntegerField(default=0)
    processed_turns = models.PositiveIntegerField(default=0)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    error_message = models.CharField(max_length=255, blank=True, default="")

    objects = models.Manager()
    active_objects = ActiveObjectsManager()

    class Meta:
        indexes = [
            models.Index(fields=["user", "-created_at"], name="membackfill_user_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["user"],
                condition=models.Q(
                    status__in=ACTIVE_BACKFILL_STATUSES,
                    is_active=True,
                    is_deleted=False,
                ),
                name="one_active_memory_backfill_per_user",
            ),
        ]

    def __str__(self):
        return (
            f"Memory backfill for user {self.user_id}: {self.status} "
            f"({self.processed_turns}/{self.total_turns})"
        )


class GroupMemoryProposal(BaseModel):
    """One person's offer of one of their memories to their group.

    ``text`` is the wording the person offered and the only thing the group's
    owner is shown. The row is erased with the memory it came from.
    """

    group = models.ForeignKey(
        "users.AccessCodeGroup",
        on_delete=models.CASCADE,
        related_name="memory_proposals",
        help_text=_("The group the memory is offered to."),
    )
    proposed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="group_memory_proposals",
        help_text=_("The member offering their own memory."),
    )
    record = models.ForeignKey(
        MemoryRecord,
        on_delete=models.CASCADE,
        related_name="group_proposals",
        help_text=_(
            "The personal memory offered. Erasing it erases this proposal and "
            "any shared copy made from it."
        ),
    )
    kind = models.CharField(
        max_length=16,
        choices=MemoryKind.choices,
        help_text=_("The memory's kind when it was offered."),
    )
    text = models.TextField(
        help_text=_("The exact wording offered; approval covers only this."),
    )
    status = models.CharField(
        max_length=16,
        choices=GroupMemoryProposalStatus.choices,
        default=GroupMemoryProposalStatus.PROPOSED,
        help_text=_("Where the proposal stands. Accepted means it is shared now."),
    )
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="group_memory_decisions",
        help_text=_("The group owner who decided."),
    )
    decided_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=_("When the group owner decided."),
    )
    reason = models.TextField(
        blank=True,
        default="",
        help_text=_("Why the owner declined, shown to the proposer."),
    )

    objects = models.Manager()
    active_objects = ActiveObjectsManager()

    class Meta:
        indexes = [
            models.Index(fields=["group", "status"], name="groupmemprop_review_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["record", "group"],
                condition=models.Q(status=GroupMemoryProposalStatus.PROPOSED),
                name="one_open_group_proposal_per_memory",
            ),
        ]

    def __str__(self):
        return f"[{self.status}] group {self.group_id} · {self.text[:60]}"


class GroupMemory(BaseModel):
    """A memory a group's owner approved for every member of the group.

    A copy of the approved wording, so later edits to the personal memory do
    not reach the group unapproved. It is erased with its proposal, and so
    with the personal memory it came from.
    """

    group = models.ForeignKey(
        "users.AccessCodeGroup",
        on_delete=models.CASCADE,
        related_name="shared_memories",
        help_text=_("The group whose members can read this."),
    )
    proposal = models.OneToOneField(
        GroupMemoryProposal,
        on_delete=models.CASCADE,
        related_name="shared_memory",
        help_text=_("The approved proposal this was copied from."),
    )
    kind = models.CharField(
        max_length=16,
        choices=MemoryKind.choices,
        help_text=_("A fact, or a rule for a situation."),
    )
    text = models.TextField(help_text=_("The approved wording."))
    embedding = VectorField(
        dimensions=EMBED_DIMS,
        null=True,
        blank=True,
        help_text=_("The personal memory's embedding when it was approved."),
    )
    contributed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="contributed_group_memories",
        help_text=_("The member who shared it."),
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="approved_group_memories",
        help_text=_("The group owner who approved it."),
    )
    approved_at = models.DateTimeField(help_text=_("When it was approved."))

    objects = models.Manager()
    active_objects = ActiveObjectsManager()

    class Meta:
        verbose_name_plural = "group memories"

    def __str__(self):
        return f"Group {self.group_id} · {self.text[:60]}"
