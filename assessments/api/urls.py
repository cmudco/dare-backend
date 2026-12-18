from django.urls import path
from rest_framework.routers import DefaultRouter

from assessments.api.views import (
    JoinAssessmentView,
    MyAssessmentsView,
    OwnedAssessmentViewSet,
)

router = DefaultRouter()
router.register(
    "assessments/owned", OwnedAssessmentViewSet, basename="owned-assessment"
)

urlpatterns = [
    path("assessments/mine/", MyAssessmentsView.as_view(), name="my-assessments"),
    path("assessments/join/", JoinAssessmentView.as_view(), name="join-assessment"),
    *router.urls,
]
