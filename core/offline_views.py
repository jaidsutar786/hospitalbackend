import hashlib
import json
import logging
from uuid import UUID

from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils.dateparse import parse_datetime
from rest_framework import serializers, status
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.models import (
    Hospital,
    HospitalMembership,
    OfflineSyncOperation,
    Patient,
    Prescription,
    Visit,
)
from core.patient_views import (
    PATIENT_WRITE_ROLES,
    PatientDetailView,
    PatientListCreateView,
)
from core.permissions import IsHospitalReceptionStaff
from core.serializers import PatientSerializer, PrescriptionDetailSerializer, VisitSerializer
from core.prescription_views import (
    PrescriptionDetailView,
    PrescriptionListCreateView,
    _prescription_queryset,
)
from core.visit_views import (
    HospitalVisitListCreateView,
    VisitDetailView,
    _has_doctor_role,
    _visit_response,
)

logger = logging.getLogger('core.monitoring')


class SyncConflict(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_code = 'sync_conflict'
    default_detail = 'The record changed on the server. Review the current version before resolving.'


class OfflineOperationSerializer(serializers.Serializer):
    operation_id = serializers.UUIDField()
    operation_type = serializers.ChoiceField(choices=(
        'create_patient',
        'update_patient',
        'create_visit',
        'update_visit',
        'create_prescription',
        'update_prescription',
    ))
    data = serializers.DictField()


def _record_data(request, operation_type, result_id):
    membership = request.hospital_membership
    if operation_type in {'create_patient', 'update_patient'}:
        record = get_object_or_404(
            Patient.objects.filter(hospital_id=membership.hospital_id),
            pk=result_id,
        )
        return PatientSerializer(record).data

    if operation_type in {'create_prescription', 'update_prescription'}:
        record = get_object_or_404(
            _prescription_queryset(request),
            pk=result_id,
        )
        return PrescriptionDetailSerializer(record, context={'request': request}).data

    record = get_object_or_404(
        Visit.objects.select_related('patient', 'assigned_doctor__profile').filter(
            hospital_id=membership.hospital_id,
            patient__hospital_id=membership.hospital_id,
        ),
        pk=result_id,
    )
    return _visit_response(record, membership, request.user)


def _check_version(record, expected_version, serializer):
    parsed_version = parse_datetime(expected_version) if isinstance(expected_version, str) else None
    if parsed_version is None or parsed_version != record.updated_at:
        raise SyncConflict({
            'code': 'conflict',
            'message': 'This record was updated on the server after your offline copy.',
            'server_record': serializer(record).data,
        })


class OfflineSyncView(APIView):
    permission_classes = [IsAuthenticated, IsHospitalReceptionStaff]

    def post(self, request):
        operation_serializer = OfflineOperationSerializer(data=request.data)
        operation_serializer.is_valid(raise_exception=True)
        operation = operation_serializer.validated_data
        membership = request.hospital_membership
        operation_id = operation['operation_id']
        operation_type = operation['operation_type']
        operation_data = operation['data']
        payload_hash = hashlib.sha256(json.dumps(
            {'operation_type': operation_type, 'data': operation_data},
            sort_keys=True,
            separators=(',', ':'),
            default=str,
        ).encode('utf-8')).hexdigest()

        with transaction.atomic():
            try:
                hospital = Hospital.objects.select_for_update().get(
                    pk=membership.hospital_id,
                    status=Hospital.Status.APPROVED,
                )
                membership = HospitalMembership.objects.select_for_update().get(
                    pk=membership.pk,
                    hospital=hospital,
                    user=request.user,
                    status=HospitalMembership.Status.ACTIVE,
                )
            except (Hospital.DoesNotExist, HospitalMembership.DoesNotExist) as error:
                raise PermissionDenied(
                    'You do not have active access to the selected hospital.'
                ) from error

            request.hospital_membership = membership
            previous = OfflineSyncOperation.objects.filter(
                hospital=hospital,
                user=request.user,
                operation_id=operation_id,
            ).first()
            if previous:
                if previous.payload_hash != payload_hash:
                    raise ValidationError({
                        'operation_id': 'This idempotency key was already used for a different operation.'
                    })
                return Response(
                    {
                        'operation_id': str(operation_id),
                        'status': 'synced',
                        'record': _record_data(request, previous.operation_type, previous.result_id),
                    },
                    status=previous.response_status,
                )

            data = dict(operation_data)
            expected_version = data.pop('base_updated_at', None)
            target_id = data.pop('record_id', None)
            if operation_type in {'create_patient', 'update_patient'} and not membership.role_assignments.filter(
                role__in=PATIENT_WRITE_ROLES,
            ).exists():
                raise PermissionDenied(
                    'Only Hospital Admins and Receptionists can register or update patients.'
                )

            if operation_type in {'update_patient', 'update_visit', 'update_prescription'}:
                if not target_id:
                    raise ValidationError({'data': 'record_id is required for update operations.'})
                try:
                    target_uuid = UUID(str(target_id))
                except (TypeError, ValueError) as error:
                    raise ValidationError({'data': 'record_id must be a valid UUID.'}) from error
                record_model = {
                    'update_patient': Patient,
                    'update_visit': Visit,
                    'update_prescription': Prescription,
                }[operation_type]
                record = get_object_or_404(
                    record_model.objects.select_for_update().filter(hospital=hospital),
                    pk=target_uuid,
                )
                if operation_type == 'update_patient':
                    record_serializer = PatientSerializer
                elif operation_type == 'update_visit':
                    record_serializer = lambda item: VisitSerializer(
                        item,
                        context={
                            'can_view_clinical': _has_doctor_role(membership),
                            'viewer_id': request.user.pk,
                        },
                    )
                else:
                    record_serializer = lambda item: PrescriptionDetailSerializer(
                        item,
                        context={'request': request},
                    )
                try:
                    _check_version(record, expected_version, record_serializer)
                except SyncConflict:
                    logger.warning(
                        'Offline synchronization conflict operation_type=%s',
                        operation_type,
                    )
                    raise

            request_data = request._full_data
            request._full_data = data
            try:
                if operation_type == 'create_patient':
                    result = PatientListCreateView().post(request)
                elif operation_type == 'update_patient':
                    result = PatientDetailView().patch(request, target_uuid)
                elif operation_type == 'create_visit':
                    result = HospitalVisitListCreateView().post(request)
                elif operation_type == 'update_visit':
                    result = VisitDetailView().patch(request, target_uuid)
                elif operation_type == 'create_prescription':
                    result = PrescriptionListCreateView().post(request)
                else:
                    result = PrescriptionDetailView().patch(request, target_uuid)
            finally:
                request._full_data = request_data

            result_id = str(result.data['id'])
            OfflineSyncOperation.objects.create(
                hospital=hospital,
                user=request.user,
                operation_id=operation_id,
                operation_type=operation_type,
                payload_hash=payload_hash,
                result_id=result_id,
                response_status=result.status_code,
            )
            return Response(
                {
                    'operation_id': str(operation_id),
                    'status': 'synced',
                    'record': result.data,
                },
                status=result.status_code,
            )
