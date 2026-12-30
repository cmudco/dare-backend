from django.urls import path

from skills.api.views import SkillListView

app_name = "skills"

urlpatterns = [
    path("api/skills/", SkillListView.as_view(), name="skill-list"),
]
