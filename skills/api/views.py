from drf_spectacular.utils import extend_schema
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from skills.api.serializers import SkillSerializer
from skills.services.library import list_skills


class SkillListView(APIView):
    """The skills a person can pick, without what is written for the model."""

    permission_classes = [IsAuthenticated]

    @extend_schema(responses=SkillSerializer(many=True))
    def get(self, request):
        return Response(SkillSerializer(list_skills(), many=True).data)
