from django.core.management.base import BaseCommand

from mcp.domain.dare_actions import LeftOut
from mcp.services.action_catalog import catalog

# What a developer can put right; the other reasons are meant.
_TO_FIX = (
    LeftOut.NO_DESCRIPTION,
    LeftOut.NO_FIELDS,
    LeftOut.INSIDE,
    LeftOut.SAME_NAME,
    LeftOut.BROKEN,
)


class Command(BaseCommand):
    help = (
        "Shows which endpoints Ask DARE offers, and which it cannot offer yet because "
        "their description is missing something."
    )

    def handle(self, *args, **options):
        found = catalog()
        by_itself = [a for a in found.actions.values() if not a.is_noted]
        self._list(
            f"Offered with a note: {len(found.actions) - len(by_itself)}. "
            f"Offered from the API alone: {len(by_itself)}.",
            [f"{a.name}: {a.method} {a.path}  {a.does}" for a in by_itself],
        )
        for reason in LeftOut:
            left_out = [e for e, why in found.left_out if why == reason]
            if left_out:
                title = f"{reason} {len(left_out)} left out."
                self._list(
                    self.style.WARNING(title) if reason in _TO_FIX else title,
                    [f"{e.method} {e.path}  ({e.handler})" for e in left_out],
                )
        for title, rows in (
            ("These notes belong to no endpoint any more.", found.stale_notes),
            ("These could not be read; the log says why.", found.unreadable),
        ):
            if rows:
                self._list(self.style.WARNING(title), list(rows))

    def _list(self, title: str, rows: list) -> None:
        self.stdout.write(f"\n{title}")
        for row in rows:
            self.stdout.write(f"  {row}")
