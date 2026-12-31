"""Count existing documents with o200k, as uploads are counted now."""

import logging

from django.db import migrations

from core.services.token_counting import O200K, count_tokens

logger = logging.getLogger(__name__)

BATCH_SIZE = 50
PROCESSED = 1


def backfill(apps, schema_editor):
    # Database rows of this migration's own File only: the app's models, which
    # storage backends also load, may have columns that later migrations add.
    # A file without saved text is counted when it is first measured.
    File = apps.get_model("files", "File")
    files = File._base_manager.filter(
        is_active=True,
        is_deleted=False,
        is_media=False,
        status=PROCESSED,
        extracted_text__isnull=False,
    ).exclude(token_counts__has_key=O200K)
    logger.info("Token counts: %s files to count", files.count())
    for file in files.only("extracted_text", "token_counts").iterator(BATCH_SIZE):
        file.token_counts[O200K] = count_tokens(file.extracted_text)
        file.save(update_fields=["token_counts"])


class Migration(migrations.Migration):

    dependencies = [
        ("files", "0030_file_token_counts"),
    ]

    operations = [
        migrations.RunPython(backfill, migrations.RunPython.noop, elidable=True),
    ]
