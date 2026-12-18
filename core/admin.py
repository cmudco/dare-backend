import openai
from django import forms
from django.contrib import admin
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.html import format_html_join
from django.utils.safestring import mark_safe
from django.utils.translation import gettext_lazy as _
from google.genai import errors as genai_errors

from config import env
from core.constants import BackgroundModelSource, BackgroundTask
from core.helpers.embeddings import EmbeddingClient
from core.models import DareConfig, PlatformSettings
from core.services.background_model_service import (
    BackgroundModelUnavailable,
    platform_background_model,
)
from core.services.embedding_settings import active_embedding
from core.services.embedding_switch import (
    EmbeddingModelUnusable,
    switch_embedding_model,
    usable_dimensions,
)
from files.tasks import reembeddable_files


class PlatformSettingsForm(forms.ModelForm):
    embedding_model = forms.ChoiceField(
        required=False,
        label=_("Embedding model"),
        help_text=_(
            "Models served by the embedding provider set in the environment "
            "(EMBEDDING_PROVIDER)."
        ),
    )
    confirm_reembed = forms.BooleanField(
        required=False, label=_("Re-embed every document with the new model")
    )

    class Meta:
        model = PlatformSettings
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields["embedding_model"]
        try:
            served = EmbeddingClient().served_models()
        except (openai.OpenAIError, genai_errors.APIError) as error:
            served = []
            field.help_text = _("Couldn't list the provider's models: %(error)s") % {
                "error": error
            }
        current = self.instance.embedding_model
        if current and current not in served:
            served.append(current)
        default = _("Environment default (%(model)s)") % {"model": env.EMBEDDING_MODEL}
        field.choices = [("", default), *((name, name) for name in served)]

    def clean(self):
        cleaned = super().clean()
        model = cleaned.get("embedding_model", "")
        if model == self.instance.embedding_model:
            return cleaned
        if not cleaned.get("confirm_reembed"):
            self.add_error(
                "confirm_reembed",
                _(
                    "Changing the embedding model re-embeds all %(count)s documents. "
                    "Search finds each document again once it is re-embedded."
                )
                % {"count": reembeddable_files().count()},
            )
        elif model:
            try:
                cleaned["embedding_dimensions"] = usable_dimensions(model)
            except EmbeddingModelUnusable as error:
                self.add_error("embedding_model", str(error))
        return cleaned


@admin.register(DareConfig)
class DareConfigAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "project_email",
        "is_active",
        "is_deleted",
        "updated_at",
        "created_at",
    )
    search_fields = ("project_email",)
    list_filter = ("is_active", "is_deleted", "created_at", "updated_at")
    readonly_fields = ("created_at", "updated_at")


@admin.register(PlatformSettings)
class PlatformSettingsAdmin(admin.ModelAdmin):
    form = PlatformSettingsForm
    fieldsets = (
        (None, {"fields": ("background_model",)}),
        (
            _("Per-task overrides (optional)"),
            {
                "fields": tuple(PlatformSettings.TASK_FIELDS.values()),
                "description": _(
                    "Pick a different model for one task, for example a cheaper "
                    "model for titles. Users who chose their own background model "
                    "in Settings, and LiteLLM keys with a background model, keep "
                    "using theirs."
                ),
            },
        ),
        (
            _("Embeddings"),
            {"fields": ("embedding_model", "confirm_reembed", "embedding_in_use")},
        ),
        (_("In use now"), {"fields": ("models_in_use", "updated_at")}),
    )
    readonly_fields = ("models_in_use", "embedding_in_use", "updated_at")

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if "embedding_model" in form.changed_data:
            switch_embedding_model(
                obj.embedding_model, form.cleaned_data.get("embedding_dimensions")
            )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        settings, _created = PlatformSettings.objects.get_or_create(
            pk=PlatformSettings.SINGLETON_ID
        )
        return redirect(
            reverse("admin:core_platformsettings_change", args=[settings.pk])
        )

    @admin.display(description=_("Embedding in use"))
    def embedding_in_use(self, obj):
        embedding = active_embedding()
        return _(
            "%(model)s · %(dimensions)s dimensions · collection %(collection)s"
        ) % {
            "model": embedding.model,
            "dimensions": embedding.dimensions,
            "collection": embedding.collection,
        }

    @admin.display(description=_("Platform models"))
    def models_in_use(self, obj):
        rows = []
        for task in BackgroundTask:
            try:
                model, source = platform_background_model(task)
                line = _("%(name)s (%(identifier)s) · %(source)s") % {
                    "name": model.name,
                    "identifier": model.identifier,
                    "source": BackgroundModelSource(source).label,
                }
            except BackgroundModelUnavailable as error:
                line = str(error)
            rows.append((task.label, line))
        return format_html_join(mark_safe("<br>"), "{}: {}", rows)
