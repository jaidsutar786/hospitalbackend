from django.db import IntegrityError, transaction
from django.db.models import Count, Max, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.models import (
    Hospital,
    HospitalMembership,
    Prescription,
    PrescriptionItem,
    Visit,
)
from core.permissions import IsHospitalReceptionStaff
from core.serializers import (
    PrescriptionCreateSerializer,
    PrescriptionDetailSerializer,
    PrescriptionListFilterSerializer,
    PrescriptionListSerializer,
    PrescriptionMedicineSearchSerializer,
    PrescriptionUpdateSerializer,
)
from core.visit_views import VisitPagination


class PrescriptionConflict(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = 'This visit already has a prescription.'
    default_code = 'prescription_exists'


def _membership_roles(membership):
    return set(membership.role_assignments.values_list('role', flat=True))


def _is_receptionist(membership):
    return HospitalMembership.Role.RECEPTIONIST in _membership_roles(membership)


def _is_doctor(membership):
    return HospitalMembership.Role.DOCTOR in _membership_roles(membership)


def _require_prescription_access(membership):
    roles = _membership_roles(membership)
    if not roles.intersection({
        HospitalMembership.Role.DOCTOR,
        HospitalMembership.Role.RECEPTIONIST,
    }):
        raise PermissionDenied('Only Doctors and Receptionists can access prescriptions.')


def _lock_prescription_context(request):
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
    _require_prescription_access(membership)
    request.hospital_membership = membership
    return hospital, membership


def _prescription_queryset(request, prefetch_items=True):
    membership = request.hospital_membership
    queryset = Prescription.objects.filter(
        hospital_id=request.hospital_membership.hospital_id,
        visit__hospital_id=request.hospital_membership.hospital_id,
    ).select_related(
        'hospital',
        'patient',
        'visit',
        'prescribing_doctor__profile',
    )
    if not _is_receptionist(membership):
        queryset = queryset.filter(
            prescribing_doctor=request.user,
            visit__assigned_doctor=request.user,
        )
    if prefetch_items:
        queryset = queryset.prefetch_related('medicine_items')
    return queryset


def _visit_for_prescription(request, hospital, visit_id, lock=False):
    queryset = Visit.objects.filter(
        hospital=hospital,
        patient__hospital=hospital,
    )
    if not _is_receptionist(request.hospital_membership):
        queryset = queryset.filter(assigned_doctor=request.user)
    if lock:
        queryset = queryset.select_for_update(of=('self',))
    return get_object_or_404(queryset, pk=visit_id)


def _complete_visit(request, visit, clinical_details):
    membership = request.hospital_membership
    roles = _membership_roles(membership)
    is_assigned_doctor = (
        HospitalMembership.Role.DOCTOR in roles
        and visit.assigned_doctor_id == request.user.pk
        and not roles.intersection({
            HospitalMembership.Role.HOSPITAL_ADMIN,
            HospitalMembership.Role.RECEPTIONIST,
        })
    )
    if not is_assigned_doctor and not _is_receptionist(membership):
        raise PermissionDenied('Only the assigned Doctor or a Receptionist can complete a visit.')
    if clinical_details and not is_assigned_doctor:
        raise PermissionDenied('Only the assigned Doctor can save clinical details.')
    if visit.status == Visit.Status.COMPLETED:
        if clinical_details:
            raise ValidationError({
                'clinical_details': 'Clinical details cannot be changed after visit completion.'
            })
        return
    if visit.status != Visit.Status.IN_PROGRESS:
        raise ValidationError({'complete_visit': 'Only an In Progress visit can be completed.'})

    for field, value in (clinical_details or {}).items():
        setattr(visit, field, value)
    visit.status = Visit.Status.COMPLETED
    visit.updated_by = request.user
    visit.save()


class PrescriptionListCreateView(APIView):
    permission_classes = [IsAuthenticated, IsHospitalReceptionStaff]
    pagination_class = VisitPagination

    def get(self, request):
        membership = request.hospital_membership
        _require_prescription_access(membership)
        filter_names = (
            'patient_id',
            'visit_id',
            'prescription_date',
            'prescription_number',
            'status',
        )
        filter_data = {
            name: request.query_params[name]
            for name in filter_names
            if name in request.query_params
        }
        filter_serializer = PrescriptionListFilterSerializer(data=filter_data)
        filter_serializer.is_valid(raise_exception=True)
        filters = filter_serializer.validated_data

        queryset = _prescription_queryset(request, prefetch_items=False).annotate(
            medicine_count=Count('medicine_items', distinct=True),
        ).order_by('-prescription_date', '-id')
        if 'patient_id' in filters:
            queryset = queryset.filter(patient_id=filters['patient_id'])
        if 'visit_id' in filters:
            queryset = queryset.filter(visit_id=filters['visit_id'])
        if 'prescription_date' in filters:
            queryset = queryset.filter(
                prescription_date__date=filters['prescription_date'],
            )
        if 'prescription_number' in filters:
            queryset = queryset.filter(
                prescription_number__iexact=filters['prescription_number'].strip(),
            )
        if 'status' in filters:
            queryset = queryset.filter(status=filters['status'])

        paginator = self.pagination_class()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response(
            PrescriptionListSerializer(page, many=True).data,
        )

    def post(self, request):
        _require_prescription_access(request.hospital_membership)
        serializer = PrescriptionCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        validated = serializer.validated_data

        try:
            with transaction.atomic():
                hospital, _ = _lock_prescription_context(request)
                visit = _visit_for_prescription(
                    request,
                    hospital,
                    validated['visit_id'],
                    lock=True,
                )
                if visit.status != Visit.Status.IN_PROGRESS:
                    raise ValidationError({
                        'visit_id': 'A prescription can only be created for an In Progress visit.'
                    })
                if Prescription.objects.filter(visit=visit).exists():
                    raise PrescriptionConflict()

                sequence = (
                    Prescription.objects.filter(hospital=hospital)
                    .aggregate(last_sequence=Max('sequence'))['last_sequence']
                    or 0
                ) + 1
                prescription = Prescription.objects.create(
                    hospital=hospital,
                    patient=visit.patient,
                    visit=visit,
                    prescribing_doctor=visit.assigned_doctor,
                    sequence=sequence,
                    prescription_number=f'RX-{sequence:06d}',
                    general_instructions=validated.get('general_instructions', '').strip(),
                    status=Prescription.Status.ISSUED,
                    prescription_date=timezone.now(),
                    created_by=request.user,
                    updated_by=request.user,
                )
                PrescriptionItem.objects.bulk_create([
                    PrescriptionItem(prescription=prescription, **item)
                    for item in validated['medicine_items']
                ])
                if validated.get('complete_visit'):
                    _complete_visit(
                        request,
                        visit,
                        validated.get('clinical_details'),
                    )
        except IntegrityError as error:
            raise PrescriptionConflict() from error

        prescription = _prescription_queryset(request).get(pk=prescription.pk)
        return Response(
            PrescriptionDetailSerializer(
                prescription,
                context={'request': request},
            ).data,
            status=status.HTTP_201_CREATED,
        )


class PrescriptionMedicineSearchView(APIView):
    permission_classes = [IsAuthenticated, IsHospitalReceptionStaff]

    def get(self, request):
        _require_prescription_access(request.hospital_membership)
        serializer = PrescriptionMedicineSearchSerializer(data=request.query_params)
        serializer.is_valid(raise_exception=True)
        search = serializer.validated_data.get('search', '').strip()
        if len(search) < 2:
            return Response([])

        suggestions = PrescriptionItem.objects.filter(
            prescription__hospital_id=request.hospital_membership.hospital_id,
            prescription__status=Prescription.Status.ISSUED,
        )
        if not _is_receptionist(request.hospital_membership):
            suggestions = suggestions.filter(
                prescription__prescribing_doctor=request.user,
                prescription__visit__assigned_doctor=request.user,
            )
        suggestions = suggestions.filter(
            Q(medicine_name__icontains=search)
            | Q(generic_name__icontains=search)
        ).values(
            'medicine_name',
            'generic_name',
        ).distinct().order_by(
            'medicine_name',
            'generic_name',
        )[:20]
        return Response(list(suggestions))


class PrescriptionDetailView(APIView):
    permission_classes = [IsAuthenticated, IsHospitalReceptionStaff]

    def get_prescription(self, request, prescription_id, lock=False):
        queryset = _prescription_queryset(request)
        if lock:
            queryset = queryset.select_for_update(of=('self',))
        return get_object_or_404(queryset, pk=prescription_id)

    def get(self, request, prescription_id):
        _require_prescription_access(request.hospital_membership)
        prescription = self.get_prescription(request, prescription_id)
        return Response(PrescriptionDetailSerializer(
            prescription,
            context={'request': request},
        ).data)

    def patch(self, request, prescription_id):
        _require_prescription_access(request.hospital_membership)
        serializer = PrescriptionUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        changes = serializer.validated_data
        if not changes:
            raise ValidationError({'detail': 'Provide at least one field to update.'})

        with transaction.atomic():
            hospital, membership = _lock_prescription_context(request)
            prescription = self.get_prescription(request, prescription_id, lock=True)
            visit = _visit_for_prescription(
                request,
                hospital,
                prescription.visit_id,
                lock=True,
            )
            if _is_receptionist(membership) and visit.status != Visit.Status.IN_PROGRESS:
                raise PermissionDenied(
                    'Receptionists can only edit prescriptions for In Progress visits.'
                )
            requested_status = changes.get('status')
            has_content_changes = bool(
                'general_instructions' in changes
                or 'medicine_items' in changes
                or 'remove_item_ids' in changes
            )
            complete_visit = changes.get('complete_visit', False)
            clinical_details = changes.get('clinical_details')
            if requested_status == Prescription.Status.CANCELLED and complete_visit:
                raise ValidationError({
                    'status': 'A prescription cannot be cancelled while completing the visit.'
                })

            if prescription.status == Prescription.Status.CANCELLED:
                raise ValidationError({'status': 'A cancelled prescription cannot be changed.'})
            if requested_status == Prescription.Status.DRAFT:
                raise ValidationError({'status': 'A prescription cannot be moved back to Draft.'})
            if (
                requested_status == Prescription.Status.CANCELLED
                and not (
                    _is_doctor(membership)
                    and visit.assigned_doctor_id == request.user.pk
                    and not _is_receptionist(membership)
                )
            ):
                raise PermissionDenied('Only the assigned Doctor can cancel a prescription.')
            if prescription.status == Prescription.Status.ISSUED:
                if requested_status not in (None, Prescription.Status.CANCELLED):
                    raise ValidationError({
                        'detail': 'This prescription is already saved.'
                    })

            if requested_status == Prescription.Status.CANCELLED and has_content_changes:
                raise ValidationError({
                    'detail': 'Cancel a prescription separately from editing its contents.'
                })

            item_updates = changes.get('medicine_items', [])
            item_ids = [item['id'] for item in item_updates if 'id' in item]
            remove_ids = changes.get('remove_item_ids', [])
            existing_items = {
                item.id: item
                for item in PrescriptionItem.objects.select_for_update().filter(
                    prescription=prescription,
                )
            }
            referenced_ids = set(item_ids).union(remove_ids)
            if not referenced_ids.issubset(existing_items):
                raise ValidationError({
                    'medicine_items': 'Every item ID must belong to this prescription.'
                })

            remaining_count = len(existing_items) - len(remove_ids)
            remaining_count += sum('id' not in item for item in item_updates)
            if remaining_count < 1:
                raise ValidationError({
                    'medicine_items': 'A prescription must keep at least one medicine item.'
                })

            for item_data in item_updates:
                values = dict(item_data)
                item_id = values.pop('id', None)
                if item_id is None:
                    PrescriptionItem.objects.create(prescription=prescription, **values)
                else:
                    item = existing_items[item_id]
                    for field, value in values.items():
                        setattr(item, field, value)
                    item.save()
            if remove_ids:
                PrescriptionItem.objects.filter(
                    prescription=prescription,
                    id__in=remove_ids,
                ).delete()

            if 'general_instructions' in changes:
                prescription.general_instructions = changes['general_instructions'].strip()
            if requested_status == Prescription.Status.ISSUED:
                if not PrescriptionItem.objects.filter(prescription=prescription).exists():
                    raise ValidationError({
                        'medicine_items': 'Add at least one medicine before issuing the prescription.'
                    })
                prescription.status = Prescription.Status.ISSUED
                prescription.prescription_date = timezone.now()
            elif requested_status == Prescription.Status.CANCELLED:
                prescription.status = Prescription.Status.CANCELLED
                prescription.cancelled_at = timezone.now()
            elif prescription.status == Prescription.Status.DRAFT:
                prescription.status = Prescription.Status.ISSUED
                prescription.prescription_date = timezone.now()
            prescription.updated_by = request.user
            prescription.save()
            if complete_visit:
                _complete_visit(request, visit, clinical_details)

        prescription = _prescription_queryset(request).get(pk=prescription.pk)
        return Response(PrescriptionDetailSerializer(
            prescription,
            context={'request': request},
        ).data)
