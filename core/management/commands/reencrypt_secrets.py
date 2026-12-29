from django.apps import apps
from django.core.management.base import BaseCommand, CommandError

from core.services.encrypted_values import rewrite_encrypted_values
from core.utils.encryption import decrypt_value, encrypt_value


class Command(BaseCommand):
    help = "Encrypt every saved secret again with the first of ENCRYPTION_KEYS."

    def handle(self, *args, **options):
        unreadable = rewrite_encrypted_values(
            apps, lambda stored: encrypt_value(decrypt_value(stored))
        )
        if unreadable:
            raise CommandError("No key opens these:\n" + "\n".join(unreadable))
        self.stdout.write("Every saved secret now uses the first key.")
