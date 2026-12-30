from django.db import transaction
from django.db.utils import DatabaseError
from django.core.exceptions import ValidationError as DjangoValidationError
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from rest_framework import serializers, status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.models import (
    HospitalMembership,
    Patient,
    PatientDocument,
    PatientDocumentAccessLog,
    Visit,
)
from core.permissions import IsHospitalClinicalStaff
from core.serializers import PatientDocumentUploadSerializer


def _has_hospital_admin_role(membership):
    return membership.role_assignments.filter(
        role=HospitalMembership.Role.HOSPITAL_ADMIN,
    ).exists()


def _document_queryset(request):
    membership = request.hospital_membership
    queryset = PatientDocument.objects.filter(
        hospital_id=membership.hospital_id,
    ).select_related('visit')
    if not _has_hospital_admin_role(membership):
        queryset = queryset.filter(visit__assigned_doctor=request.user)
    return queryset


class PatientDocumentListCreateView(APIView):
    permission_classes = [IsAuthenticated, IsHospitalClinicalStaff]
    parser_classes = [MultiPartParser, FormParser]

    def get(self, request, patient_id):
        patient = get_object_or_404(
            Patient.objects.filter(hospital_id=request.hospital_membership.hospital_id),
            pk=patient_id,
        )
        documents = _document_queryset(request).filter(patient=patient).order_by('-created_at')
        return Response([
            {
                'id': str(document.id),
                'visit_id': str(document.visit_id) if document.visit_id else None,
                'original_filename': document.original_filename,
                'content_type': document.content_type,
                'file_size': document.file_size,
                'created_at': document.created_at,
            }
            for document in documents
        ])

    def post(self, request, patient_id):
        membership = request.hospital_membership
        patient = get_object_or_404(
            Patient.objects.filter(hospital_id=membership.hospital_id),
            pk=patient_id,
        )
        serializer = PatientDocumentUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        visit_id = serializer.validated_data.get('visit_id')
        is_hospital_admin = _has_hospital_admin_role(membership)

        visit = None
        if visit_id:
            visit = get_object_or_404(
                Visit.objects.filter(
                    hospital_id=membership.hospital_id,
                    patient=patient,
                ),
                pk=visit_id,
            )
        if not is_hospital_admin and (
            visit is None or visit.assigned_doctor_id != request.user.pk
        ):
            raise serializers.ValidationError({
                'visit_id': 'Doctors may upload documents only to their assigned visits.'
            })

        upload = serializer.validated_data['file']
        document = PatientDocument(
            hospital_id=membership.hospital_id,
            patient=patient,
            visit=visit,
            uploaded_by=request.user,
            file=upload,
            original_filename=serializer.original_filename,
            content_type=serializer.content_type,
            file_size=upload.size,
        )
        try:
            with transaction.atomic():
                document.save()
                PatientDocumentAccessLog.objects.create(
                    hospital_id=membership.hospital_id,
                    document=document,
                    actor=request.user,
                    action=PatientDocumentAccessLog.Action.UPLOADED,
                )
        except (DatabaseError, DjangoValidationError, OSError):
            if document.file and document.file.name:
                document.file.storage.delete(document.file.name)
            raise

        return Response(
            {
                'id': str(document.id),
                'visit_id': str(document.visit_id) if document.visit_id else None,
                'original_filename': document.original_filename,
                'content_type': document.content_type,
                'file_size': document.file_size,
                'created_at': document.created_at,
            },
            status=status.HTTP_201_CREATED,
        )


class PatientDocumentDownloadView(APIView):
    permission_classes = [IsAuthenticated, IsHospitalClinicalStaff]

    def get(self, request, document_id):
        document = get_object_or_404(_document_queryset(request), pk=document_id)
        if not document.file.storage.exists(document.file.name):
            return Response(
                {'detail': 'The requested document is unavailable.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        PatientDocumentAccessLog.objects.create(
            hospital_id=request.hospital_membership.hospital_id,
            document=document,
            actor=request.user,
            action=PatientDocumentAccessLog.Action.DOWNLOADED,
        )
        response = FileResponse(
            document.file.open('rb'),
            as_attachment=True,
            filename=document.original_filename,
            content_type=document.content_type,
        )
        response['Cache-Control'] = 'private, no-store'
        response['X-Content-Type-Options'] = 'nosniff'
        return response
