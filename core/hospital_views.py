from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions import IsHospitalAdmin
from core.serializers import HospitalLogoSerializer, HospitalLogoUpdateSerializer


class HospitalLogoView(APIView):
    permission_classes = [IsAuthenticated, IsHospitalAdmin]

    def get(self, request):
        hospital = request.hospital_membership.hospital
        return Response(HospitalLogoSerializer(
            hospital,
            context={'request': request},
        ).data)

    def patch(self, request):
        hospital = request.hospital_membership.hospital
        serializer = HospitalLogoUpdateSerializer(
            hospital,
            data=request.data,
            partial=True,
        )
        serializer.is_valid(raise_exception=True)
        hospital = serializer.save()
        return Response(HospitalLogoSerializer(
            hospital,
            context={'request': request},
        ).data, status=status.HTTP_200_OK)
