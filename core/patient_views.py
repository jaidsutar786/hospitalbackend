from django.db import transaction
from django.db.models import Max, Q
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.models import (
    Hospital,
    HospitalMembership,
    Patient,
)
from core.permissions import IsHospitalReceptionStaff
from core.serializers import PatientSerializer

PATIENT_WRITE_ROLES = (
    HospitalMembership.Role.HOSPITAL_ADMIN,
    HospitalMembership.Role.RECEPTIONIST,
)


class PatientPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = 'page_size'
    max_page_size = 100

    def get_page_size(self, request):
        raw_page_size = request.query_params.get(self.page_size_query_param)
        if raw_page_size is not None:
            try:
                page_size = int(raw_page_size)
            except (TypeError, ValueError) as error:
                raise ValidationError({
                    self.page_size_query_param: 'Page size must be an integer.'
                }) from error
            if page_size < 1:
                raise ValidationError({
                    self.page_size_query_param: 'Page size must be at least 1.'
                })
        return super().get_page_size(request)


def _lock_patient_write_context(request):
    membership_id = request.hospital_membership.pk
    hospital_id = request.hospital_membership.hospital_id
    try:
        hospital = Hospital.objects.select_for_update().get(
            pk=hospital_id,
            status=Hospital.Status.APPROVED,
        )
    except Hospital.DoesNotExist as error:
        raise PermissionDenied('This hospital is not currently accepting patient updates.') from error

    try:
        membership = HospitalMembership.objects.select_for_update().get(
            pk=membership_id,
            hospital=hospital,
            user=request.user,
            status=HospitalMembership.Status.ACTIVE,
        )
    except HospitalMembership.DoesNotExist as error:
        raise PermissionDenied('You do not have active access to the selected hospital.') from error

    if not membership.role_assignments.filter(role__in=PATIENT_WRITE_ROLES).exists():
        raise PermissionDenied('Only Hospital Admins and Receptionists can register or update patients.')
    return hospital


def _require_patient_writer(request):
    if not request.hospital_membership.role_assignments.filter(
        role__in=PATIENT_WRITE_ROLES
    ).exists():
        raise PermissionDenied('Only Hospital Admins and Receptionists can register or update patients.')


class PatientListCreateView(APIView):
    permission_classes = [IsAuthenticated, IsHospitalReceptionStaff]
    pagination_class = PatientPagination

    def get_queryset(self, request):
        queryset = Patient.objects.filter(
            hospital=request.hospital_membership.hospital,
        )
        active_filter = request.query_params.get('active', 'active').strip().lower()
        if active_filter == 'active':
            queryset = queryset.filter(is_active=True)
        elif active_filter == 'inactive':
            queryset = queryset.filter(is_active=False)
        elif active_filter != 'all':
            raise ValidationError({'active': 'Choose active, inactive, or all.'})

        search = request.query_params.get('search', '').strip()
        search_by = request.query_params.get('search_by', 'all').strip().lower()
        if search_by not in {'all', 'name', 'mobile', 'patient_number'}:
            raise ValidationError({
                'search_by': 'Choose all, name, mobile, or patient_number.'
            })
        if len(search) > 200:
            raise ValidationError({'search': 'Search text must be 200 characters or fewer.'})
        if search:
            if search_by == 'name':
                queryset = queryset.filter(full_name__icontains=search)
            elif search_by == 'mobile':
                queryset = queryset.filter(mobile__icontains=search)
            elif search_by == 'patient_number':
                queryset = queryset.filter(patient_number__icontains=search)
            else:
                queryset = queryset.filter(
                    Q(full_name__icontains=search)
                    | Q(mobile__icontains=search)
                    | Q(patient_number__icontains=search)
                )
        return queryset.order_by('-created_at', '-id')

    def get(self, request):
        queryset = self.get_queryset(request)
        paginator = self.pagination_class()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response(PatientSerializer(page, many=True).data)

    def post(self, request):
        _require_patient_writer(request)
        serializer = PatientSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if 'is_active' in serializer.validated_data:
            raise ValidationError({
                'is_active': 'Patient status is managed after registration.'
            })

        with transaction.atomic():
            hospital = _lock_patient_write_context(request)
            last_sequence = Patient.objects.filter(
                hospital=hospital,
            ).aggregate(last_sequence=Max('sequence'))['last_sequence'] or 0
            sequence = last_sequence + 1
            patient_number = f'{hospital.hospital_code}-{sequence:06d}'
            patient = serializer.save(
                hospital=hospital,
                sequence=sequence,
                patient_number=patient_number,
                created_by=request.user,
                updated_by=request.user,
            )
        return Response(
            PatientSerializer(patient).data,
            status=status.HTTP_201_CREATED,
        )


class PatientDetailView(APIView):
    permission_classes = [IsAuthenticated, IsHospitalReceptionStaff]

    def get_patient(self, request, patient_id, lock=False):
        queryset = Patient.objects.filter(
            hospital=request.hospital_membership.hospital,
        )
        if lock:
            queryset = queryset.select_for_update()
        return get_object_or_404(queryset, pk=patient_id)

    def get(self, request, patient_id):
        patient = self.get_patient(request, patient_id)
        return Response(PatientSerializer(patient).data)

    def patch(self, request, patient_id):
        _require_patient_writer(request)
        with transaction.atomic():
            _lock_patient_write_context(request)
            patient = self.get_patient(request, patient_id, lock=True)
            serializer = PatientSerializer(patient, data=request.data, partial=True)
            serializer.is_valid(raise_exception=True)
            patient = serializer.save(updated_by=request.user)
        return Response(PatientSerializer(patient).data)
