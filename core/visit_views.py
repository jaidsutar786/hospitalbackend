from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Max
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.models import Hospital, HospitalMembership, Patient, Prescription, Visit
from core.permissions import IsHospitalReceptionStaff
from core.serializers import VisitCreateSerializer, VisitSerializer, VisitUpdateSerializer

User = get_user_model()
CLINICAL_FIELDS = {'chief_complaint', 'symptoms', 'diagnosis', 'consultation_notes'}
OPERATIONAL_FIELDS = {'assigned_doctor_id', 'visit_datetime', 'status'}
WRITER_ROLES = {
    HospitalMembership.Role.HOSPITAL_ADMIN,
    HospitalMembership.Role.RECEPTIONIST,
}


def _roles(membership):
    return set(membership.role_assignments.values_list('role', flat=True))


def _has_doctor_role(membership):
    return HospitalMembership.Role.DOCTOR in _roles(membership)


def _doctor_in_hospital(hospital, doctor_id):
    doctor = get_object_or_404(
        User.objects.filter(
            hospital_memberships__hospital=hospital,
            hospital_memberships__status=HospitalMembership.Status.ACTIVE,
            hospital_memberships__role_assignments__role=HospitalMembership.Role.DOCTOR,
            is_active=True,
        ).select_related('profile').distinct(),
        pk=doctor_id,
    )
    return doctor


def _lock_visit_write_context(request):
    try:
        hospital = Hospital.objects.select_for_update().get(
            pk=request.hospital_membership.hospital_id,
            status=Hospital.Status.APPROVED,
        )
        membership = HospitalMembership.objects.select_for_update().get(
            pk=request.hospital_membership.pk,
            hospital=hospital,
            user=request.user,
            status=HospitalMembership.Status.ACTIVE,
        )
    except (Hospital.DoesNotExist, HospitalMembership.DoesNotExist) as error:
        raise PermissionDenied('You do not have active access to the selected hospital.') from error
    request.hospital_membership = membership
    return hospital, membership


def _visit_response(visit, membership, viewer):
    return VisitSerializer(
        visit,
        context={
            'can_view_clinical': _has_doctor_role(membership),
            'viewer_id': viewer.pk,
        },
    ).data


class VisitPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = 'page_size'
    max_page_size = 100

    def get_page_size(self, request):
        raw_size = request.query_params.get(self.page_size_query_param)
        if raw_size is not None:
            try:
                page_size = int(raw_size)
            except (TypeError, ValueError) as error:
                raise ValidationError({'page_size': 'Page size must be an integer.'}) from error
            if page_size < 1:
                raise ValidationError({'page_size': 'Page size must be at least 1.'})
        return super().get_page_size(request)


class HospitalVisitListCreateView(APIView):
    permission_classes = [IsAuthenticated, IsHospitalReceptionStaff]
    pagination_class = VisitPagination

    def get(self, request):
        membership = request.hospital_membership
        queryset = Visit.objects.filter(
            hospital_id=membership.hospital_id,
        ).select_related('patient', 'assigned_doctor__profile')

        patient_id = request.query_params.get('patient_id')
        if patient_id:
            queryset = queryset.filter(patient_id=patient_id)
        visit_status = request.query_params.get('status', '').strip().lower()
        if visit_status:
            valid_statuses = {value for value, _label in Visit.Status.choices}
            if visit_status not in valid_statuses:
                raise ValidationError({'status': 'Choose a valid visit status.'})
            queryset = queryset.filter(status=visit_status)

        paginator = self.pagination_class()
        page = paginator.paginate_queryset(queryset, request, view=self)
        data = VisitSerializer(
            page,
            many=True,
            context={
                'can_view_clinical': _has_doctor_role(membership),
                'viewer_id': request.user.pk,
            },
        ).data
        return paginator.get_paginated_response(data)

    def post(self, request):
        membership = request.hospital_membership
        if not _roles(membership).intersection(WRITER_ROLES):
            raise PermissionDenied('Only Hospital Admins and Receptionists can create visits.')
        if CLINICAL_FIELDS.intersection(request.data.keys()) or 'status' in request.data:
            raise ValidationError({
                'detail': 'New visits start In Progress. Clinical notes are entered by the assigned Doctor.'
            })

        serializer = VisitCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        hospital_id = membership.hospital_id

        with transaction.atomic():
            try:
                hospital = Hospital.objects.select_for_update().get(
                    pk=hospital_id,
                    status=Hospital.Status.APPROVED,
                )
                current_membership = HospitalMembership.objects.select_for_update().get(
                    pk=membership.pk,
                    user=request.user,
                    status=HospitalMembership.Status.ACTIVE,
                )
            except (Hospital.DoesNotExist, HospitalMembership.DoesNotExist) as error:
                raise PermissionDenied('You do not have active access to the selected hospital.') from error
            if not _roles(current_membership).intersection(WRITER_ROLES):
                raise PermissionDenied('Only Hospital Admins and Receptionists can create visits.')

            patient = get_object_or_404(
                Patient.objects.filter(hospital=hospital, is_active=True),
                pk=serializer.validated_data['patient_id'],
            )
            doctor = _doctor_in_hospital(
                hospital,
                serializer.validated_data['assigned_doctor_id'],
            )
            sequence = (Visit.objects.filter(hospital=hospital).aggregate(
                last_sequence=Max('sequence'),
            )['last_sequence'] or 0) + 1
            visit = Visit.objects.create(
                hospital=hospital,
                patient=patient,
                sequence=sequence,
                visit_number=f'{hospital.hospital_code}-V{sequence:06d}',
                assigned_doctor=doctor,
                **(
                    {'visit_datetime': serializer.validated_data['visit_datetime']}
                    if 'visit_datetime' in serializer.validated_data
                    else {}
                ),
                status=Visit.Status.IN_PROGRESS,
                created_by=request.user,
                updated_by=request.user,
            )
        visit = Visit.objects.select_related('patient', 'assigned_doctor__profile').get(pk=visit.pk)
        return Response(
            _visit_response(visit, membership, request.user),
            status=status.HTTP_201_CREATED,
        )


class VisitDetailView(APIView):
    permission_classes = [IsAuthenticated, IsHospitalReceptionStaff]

    def get_visit(self, request, visit_id, lock=False):
        queryset = Visit.objects.filter(
            hospital_id=request.hospital_membership.hospital_id,
        )
        if lock:
            queryset = queryset.select_for_update(of=('self',))
        else:
            queryset = queryset.select_related('patient', 'assigned_doctor__profile')
        return get_object_or_404(queryset, pk=visit_id)

    def get(self, request, visit_id):
        visit = self.get_visit(request, visit_id)
        return Response(_visit_response(visit, request.hospital_membership, request.user))

    def patch(self, request, visit_id):
        membership = request.hospital_membership
        roles = _roles(membership)
        is_doctor_only_member = (
            HospitalMembership.Role.DOCTOR in roles
            and HospitalMembership.Role.HOSPITAL_ADMIN not in roles
            and HospitalMembership.Role.RECEPTIONIST not in roles
        )
        submitted_fields = set(request.data.keys())
        allowed_fields = CLINICAL_FIELDS | OPERATIONAL_FIELDS
        unknown_fields = submitted_fields - allowed_fields
        if unknown_fields:
            raise ValidationError({'detail': 'One or more fields cannot be updated.'})
        if is_doctor_only_member:
            if submitted_fields - CLINICAL_FIELDS - {'status'}:
                raise PermissionDenied('Doctors can update clinical details and visit status only.')
        elif not roles.intersection(WRITER_ROLES):
            raise PermissionDenied('You are not allowed to update this visit.')
        elif submitted_fields.intersection(CLINICAL_FIELDS) and HospitalMembership.Role.DOCTOR not in roles:
            raise PermissionDenied('Clinical details can only be viewed or updated by Doctors.')
        if not submitted_fields:
            raise ValidationError({'detail': 'Provide at least one field to update.'})
        if submitted_fields.intersection(OPERATIONAL_FIELDS - {'status'}) and not roles.intersection(WRITER_ROLES):
            raise PermissionDenied('Only Hospital Admins and Receptionists can change visit assignment or time.')

        serializer = VisitUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)

        with transaction.atomic():
            _hospital, membership = _lock_visit_write_context(request)
            roles = _roles(membership)
            has_doctor_role = HospitalMembership.Role.DOCTOR in roles
            can_write_operational = bool(roles.intersection(WRITER_ROLES))
            if not has_doctor_role and not can_write_operational:
                raise PermissionDenied('You are not allowed to update this visit.')
            if submitted_fields.intersection(CLINICAL_FIELDS) and not has_doctor_role:
                raise PermissionDenied('Clinical details can only be viewed or updated by Doctors.')
            if submitted_fields.intersection(OPERATIONAL_FIELDS - {'status'}) and not can_write_operational:
                raise PermissionDenied('Only Hospital Admins and Receptionists can change visit assignment or time.')
            visit = self.get_visit(request, visit_id, lock=True)
            is_assigned_doctor = has_doctor_role and visit.assigned_doctor_id == request.user.id
            if is_doctor_only_member and not is_assigned_doctor:
                raise PermissionDenied('Only the assigned Doctor can update this visit.')
            try:
                prescription = visit.prescription
            except Prescription.DoesNotExist:
                prescription = None
            if submitted_fields.intersection(CLINICAL_FIELDS) and not is_assigned_doctor:
                raise PermissionDenied('Doctors can update clinical details only for visits assigned to them.')
            if submitted_fields.intersection(CLINICAL_FIELDS) and visit.status != Visit.Status.IN_PROGRESS:
                raise ValidationError({'detail': 'Clinical notes cannot be changed after a visit is closed.'})
            if (
                'assigned_doctor_id' in submitted_fields
                and prescription
                and prescription.status != Prescription.Status.CANCELLED
            ):
                raise ValidationError({
                    'assigned_doctor_id': 'Cancel the visit prescription before reassigning its Doctor.'
                })
            values = serializer.validated_data
            if 'assigned_doctor_id' in values:
                visit.assigned_doctor = _doctor_in_hospital(
                    membership.hospital,
                    values.pop('assigned_doctor_id'),
                )
            next_status = values.get('status')
            if next_status and next_status != visit.status:
                allowed_transitions = {
                    Visit.Status.SCHEDULED: {Visit.Status.IN_PROGRESS, Visit.Status.CANCELLED},
                    Visit.Status.IN_PROGRESS: {Visit.Status.COMPLETED, Visit.Status.CANCELLED},
                    Visit.Status.COMPLETED: set(),
                    Visit.Status.CANCELLED: set(),
                }
                if next_status not in allowed_transitions[visit.status]:
                    raise ValidationError({'status': 'This visit status transition is not allowed.'})
                if (
                    next_status == Visit.Status.COMPLETED
                    and not is_assigned_doctor
                    and HospitalMembership.Role.RECEPTIONIST not in roles
                ):
                    raise PermissionDenied(
                        'Only the assigned Doctor or a Receptionist can complete a visit.'
                    )
                if (
                    next_status == Visit.Status.CANCELLED
                    and prescription
                    and prescription.status != Prescription.Status.CANCELLED
                ):
                    raise ValidationError({
                        'status': 'Cancel the active prescription before cancelling this visit.'
                    })
            for field, value in values.items():
                setattr(visit, field, value)
            visit.updated_by = request.user
            visit.save()

        visit = Visit.objects.select_related('patient', 'assigned_doctor__profile').get(pk=visit.pk)
        return Response(_visit_response(visit, membership, request.user))


class HospitalDoctorListView(APIView):
    permission_classes = [IsAuthenticated, IsHospitalReceptionStaff]

    def get(self, request):
        doctors = User.objects.filter(
            hospital_memberships__hospital_id=request.hospital_membership.hospital_id,
            hospital_memberships__status=HospitalMembership.Status.ACTIVE,
            hospital_memberships__role_assignments__role=HospitalMembership.Role.DOCTOR,
            is_active=True,
        ).select_related('profile').distinct().order_by('profile__full_name')
        return Response([
            {'id': doctor.pk, 'full_name': doctor.profile.full_name}
            for doctor in doctors
        ])


class PatientVisitHistoryView(APIView):
    permission_classes = [IsAuthenticated, IsHospitalReceptionStaff]
    pagination_class = VisitPagination

    def get(self, request, patient_id):
        membership = request.hospital_membership
        patient = get_object_or_404(
            Patient.objects.filter(hospital_id=membership.hospital_id),
            pk=patient_id,
        )
        queryset = Visit.objects.filter(
            hospital_id=membership.hospital_id,
            patient=patient,
        ).select_related('patient', 'assigned_doctor__profile').order_by(
            '-visit_datetime',
            '-id',
        )
        paginator = self.pagination_class()
        page = paginator.paginate_queryset(queryset, request, view=self)
        data = VisitSerializer(
            page,
            many=True,
            context={
                'can_view_clinical': _has_doctor_role(membership),
                'viewer_id': request.user.pk,
            },
        ).data
        return paginator.get_paginated_response(data)
