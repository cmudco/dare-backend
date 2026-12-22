import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

# Quillmark is the one first-party server, seeded by 0012 at an address on
# DARE's own network (the quillmark-mcp compose service, or 127.0.0.1 locally).
FIRST_PARTY_SLUGS = ["quillmark"]


def allow_first_party_network(apps, schema_editor):
    MCPServer = apps.get_model("mcp", "MCPServer")
    MCPServer._default_manager.filter(slug__in=FIRST_PARTY_SLUGS).update(
        public_network_only=False
    )


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("mcp", "0013_alter_mcpserver_managers"),
    ]

    operations = [
        migrations.AddField(
            model_name="mcpserver",
            name="created_by",
            field=models.ForeignKey(
                blank=True,
                help_text="Who added this server in the app; empty for servers an admin set up",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="created_mcp_servers",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        # Servers that exist today are already shown to everyone: they start
        # approved, and only servers added from now on wait for review.
        migrations.AddField(
            model_name="mcpserver",
            name="review_status",
            field=models.CharField(
                choices=[("pending", "Pending review"), ("approved", "Approved")],
                default="approved",
                help_text="Pending servers are shown only to the person who added them",
                max_length=16,
            ),
        ),
        migrations.AlterField(
            model_name="mcpserver",
            name="review_status",
            field=models.CharField(
                choices=[("pending", "Pending review"), ("approved", "Approved")],
                default="pending",
                help_text="Pending servers are shown only to the person who added them",
                max_length=16,
            ),
        ),
        migrations.AddField(
            model_name="mcpserver",
            name="public_network_only",
            field=models.BooleanField(
                default=True,
                help_text="Refuse any request to this server or its OAuth endpoints that resolves to a non-public address. Turn off only for a first-party server an admin runs on DARE's own network.",
            ),
        ),
        migrations.RunPython(allow_first_party_network, migrations.RunPython.noop),
    ]
