from importlib import import_module

from django.apps import apps
from django.core.management import CommandError, call_command
from django.db.models import TextField, Value
from django.db.models.functions import Cast
from django.test import TestCase, override_settings

from core.utils.encryption import decrypt_value, encrypt_value
from mcp.models import MCPServer, UserMCPConnection
from users.models import User

migration = import_module("core.migrations.0006_authenticated_encryption")


@override_settings(SECRET_KEY="first-secret", ENCRYPTION_KEYS=[])
class EncryptedValuesTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="ada@example.com", password="pw", syftbox_access_token="token-1"
        )
        server = MCPServer.all_objects.create(name="Test server", slug="test-server")
        self.connection = UserMCPConnection.all_objects.create(
            user=self.user,
            server=server,
            encrypted_credentials={"KEY": encrypt_value("token-2"), "EMPTY": ""},
        )

    def stored(self):
        self.connection.refresh_from_db()
        column = Cast("syftbox_access_token", TextField())
        tokens = User.objects.filter(pk=self.user.pk).annotate(stored=column)
        return (
            tokens.values_list("stored", flat=True).get(),
            self.connection.encrypted_credentials,
        )

    def assert_readable(self):
        self.assertEqual(
            User.objects.get(pk=self.user.pk).syftbox_access_token, "token-1"
        )
        credentials = self.stored()[1]
        self.assertEqual(decrypt_value(credentials["KEY"]), "token-2")
        self.assertEqual(credentials["EMPTY"], "")

    def test_the_migration_converts_saved_secrets_both_ways(self):
        migration.to_cbc(apps, None)
        token, credentials = self.stored()
        self.assertEqual(migration._cbc_decrypt(token), "token-1")
        self.assertEqual(migration._cbc_decrypt(credentials["KEY"]), "token-2")

        migration.to_gcm(apps, None)
        self.assert_readable()

    def test_secrets_moved_to_their_own_key_survive_a_new_secret_key(self):
        with override_settings(ENCRYPTION_KEYS=["own-key"]):
            self.assert_readable()
            call_command("reencrypt_secrets", verbosity=0)
        with override_settings(ENCRYPTION_KEYS=["own-key"], SECRET_KEY="second-secret"):
            self.assert_readable()

    def test_a_changed_value_is_reported_and_left_alone(self):
        changed = encrypt_value("token-2")[:-8] + "AAAAAAA="
        User.objects.filter(pk=self.user.pk).update(
            syftbox_access_token=Value(changed, output_field=TextField())
        )
        with self.assertRaisesMessage(
            CommandError, f"syftbox_access_token id={self.user.pk}"
        ):
            call_command("reencrypt_secrets")
        self.assertEqual(self.stored()[0], changed)
