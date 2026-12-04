from django import forms
from django.contrib import admin

from assessments.constants import AssessmentFeature
from assessments.models import Assessment


class AssessmentAdminForm(forms.ModelForm):
    allowed_features = forms.MultipleChoiceField(
        choices=AssessmentFeature.choices,
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text=Assessment._meta.get_field("allowed_features").help_text,
    )

    class Meta:
        model = Assessment
        fields = [
            "is_active",
            "title",
            "starts_at",
            "ends_at",
            "master_prompt",
            "student_note",
            "allowed_features",
        ]

    def clean_allowed_features(self):
        return sorted(self.cleaned_data["allowed_features"])

    def save(self, commit=True):
        # Text rewritten here no longer is the saved prompt it was copied from.
        if "master_prompt" in self.changed_data:
            self.instance.saved_prompt = None
        return super().save(commit)


class AssessmentInline(admin.StackedInline):
    """Assessment mode for an access code group, edited on the group's page."""

    model = Assessment
    form = AssessmentAdminForm
    extra = 0
    can_delete = False
    verbose_name = "Assessment mode"
    verbose_name_plural = "Assessment mode"
