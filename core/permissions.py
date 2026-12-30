from uuid import UUID

from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import BasePermission

from core.models import Hospital, HospitalMembership


class IsPlatformAdmin(BasePermission):
    message = 'Platform administrator access is required.'

    def has_permission(self, request, view):
        user = request.user
        return bool(
            user
            and user.is_authenticated
            and user.is_active
            and user.is_superuser
        )


def get_active_hospital_membership(request):
    hospital_id = request.headers.get('X-Hospital-ID')
    if not hospital_id:
        raise PermissionDenied('Select an active hospital to continue.')
    try:
        parsed_id = UUID(hospital_id)
    except (TypeError, ValueError) as error:
        raise PermissionDenied('The selected hospital is invalid.') from error

    try:
        membership = HospitalMembership.objects.select_related('hospital').get(
            user=request.user,
            hospital_id=parsed_id,
            status=HospitalMembership.Status.ACTIVE,
            hospital__status=Hospital.Status.APPROVED,
        )
    except HospitalMembership.DoesNotExist as error:
        raise PermissionDenied('You do not have active access to the selected hospital.') from error

    request.hospital_membership = membership
    return membership


class HospitalRolePermission(BasePermission):
    allowed_roles = ()

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated or not user.is_active or user.is_superuser:
            return False
        membership = get_active_hospital_membership(request)
        if self.allowed_roles and not membership.role_assignments.filter(
            role__in=self.allowed_roles
        ).exists():
            return False
        return True


class IsHospitalAdmin(HospitalRolePermission):
    allowed_roles = (HospitalMembership.Role.HOSPITAL_ADMIN,)


class IsHospitalClinicalStaff(HospitalRolePermission):
    allowed_roles = (
        HospitalMembership.Role.HOSPITAL_ADMIN,
        HospitalMembership.Role.DOCTOR,
    )


class IsHospitalReceptionStaff(HospitalRolePermission):
    allowed_roles = (
        HospitalMembership.Role.HOSPITAL_ADMIN,
        HospitalMembership.Role.DOCTOR,
        HospitalMembership.Role.RECEPTIONIST,
    )
