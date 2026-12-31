"""0031 counts documents on a database that later migrations haven't changed yet."""

from importlib import import_module

from django.contrib.auth import get_user_model
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

from core.services.token_counting import O200K, count_tokens
from files.models import File

BEFORE = ("files", "0030_file_token_counts")
# Takes back owner_awaits_result, which the app's File model already has.
OLDER_DATABASE = ("files", "0033_queued_processing_stage")
migration = import_module("files.migrations.0031_backfill_provider_token_counts")


class TokenCountMigrationTests(TransactionTestCase):
    """TransactionTestCase because migrations run outside the test transaction."""

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_counts_documents_before_the_newer_columns_exist(self):
        owner = get_user_model().objects.create_user(email="ranger@example.test")
        text = "Zion National Park opened in 1919."
        for name, saved_text in (("zion.txt", text), ("never-parsed.txt", None)):
            File._base_manager.create(
                user=owner,
                name=name,
                file=name,
                extracted_text=saved_text,
                status=migration.PROCESSED,
            )
        executor = MigrationExecutor(connection)
        executor.migrate([OLDER_DATABASE])
        older_apps = executor.loader.project_state([BEFORE]).apps

        migration.backfill(older_apps, None)

        files = older_apps.get_model("files", "File")._base_manager
        self.assertEqual(
            dict(files.values_list("name", "token_counts")),
            {"zion.txt": {O200K: count_tokens(text)}, "never-parsed.txt": {}},
        )
