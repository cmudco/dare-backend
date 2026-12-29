from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from assessments.api.serializers import (
    AssessmentSettingsSerializer,
    JoinAssessmentSerializer,
    OwnedGroupSerializer,
    ParticipantSerializer,
    StudentAssessmentSerializer,
    TranscriptQuerySerializer,
    TranscriptRowSerializer,
)
from assessments.models import Assessment
from assessments.services.participation import (
    JoinRefused,
    join_by_code,
    participants,
    running_assessment_for,
    upcoming_assessments,
)
from assessments.services.transcripts import (
    export_filename,
    participant_summaries,
    transcript_messages,
    transcript_row,
    write_csv,
)
from users.models import AccessCodeGroup


class MyAssessmentsView(APIView):
    """The assessment locking the signed-in user, and the ones still to start.

    ``server_time`` lets the browser count down against this server's clock.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        running = running_assessment_for(request.user)
        upcoming = upcoming_assessments(request.user)
        return Response(
            {
                "server_time": timezone.now(),
                "running": (
                    StudentAssessmentSerializer(running).data if running else None
                ),
                "upcoming": StudentAssessmentSerializer(upcoming, many=True).data,
            }
        )


class JoinAssessmentView(APIView):
    """Enroll the signed-in user in an assessment by its access code."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = JoinAssessmentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            assessment = join_by_code(
                request.user, serializer.validated_data["access_code"]
            )
        except JoinRefused as refused:
            return Response(
                {"detail": str(refused), "code": refused.refusal.value},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(StudentAssessmentSerializer(assessment).data)


class OwnedAssessmentViewSet(viewsets.GenericViewSet):
    """An instructor's groups: assessment settings, participants and transcripts."""

    permission_classes = [IsAuthenticated]
    serializer_class = OwnedGroupSerializer
    lookup_url_kwarg = "group_id"
    pagination_class = None

    def get_queryset(self):
        return (
            AccessCodeGroup.objects.filter(
                group_owner=self.request.user, is_active=True
            )
            .select_related("assessment__saved_prompt")
            .order_by("access_code")
        )

    def list(self, request):
        return Response(self.get_serializer(self.get_queryset(), many=True).data)

    def update(self, request, group_id=None):
        """Create the group's assessment, or replace its settings."""
        group = self.get_object()
        serializer = AssessmentSettingsSerializer(
            getattr(group, "assessment", None),
            data=request.data,
            context=self.get_serializer_context(),
        )
        serializer.is_valid(raise_exception=True)
        group.assessment = serializer.save(group=group)
        return Response(self.get_serializer(group).data)

    @action(detail=True, methods=["get"])
    def participants(self, request, group_id=None):
        students = participant_summaries(self._assessment())
        return Response(ParticipantSerializer(students, many=True).data)

    @action(detail=True, methods=["get"])
    def transcript(self, request, group_id=None):
        """Every message of the assessment, or of one ``student``, as flat rows."""
        query = TranscriptQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        messages = transcript_messages(
            self._assessment(), student_id=query.validated_data.get("student")
        )
        rows = [transcript_row(message) for message in messages]
        return Response(TranscriptRowSerializer(rows, many=True).data)

    @action(detail=True, methods=["get"])
    def export(self, request, group_id=None):
        """The transcript as a CSV file: every student, or one ``student``."""
        query = TranscriptQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        assessment = self._assessment()
        student_id = query.validated_data.get("student")
        student = (
            get_object_or_404(participants(assessment), pk=student_id)
            if student_id is not None
            else None
        )
        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = (
            f'attachment; filename="{export_filename(assessment, student)}"'
        )
        write_csv(assessment, response, student_id=student_id)
        return response

    def _assessment(self) -> Assessment:
        """The owned group's assessment; a group that never had one is a 404."""
        return get_object_or_404(Assessment, group=self.get_object())
