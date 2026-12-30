from django.db.models import Count, Q
from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.models import (
    AccountProfile,
    HospitalMembership,
    StaffAuditLog,
    StaffInvitation,
)
from core.permissions import IsHospitalReceptionStaff

STAFF_ACTIVITY_LABELS = {
    'staff_invited': 'Sent a staff invitation',
    'invitation_resent': 'Resent a staff invitation',
    'invitation_revoked': 'Revoked a staff invitation',
    'staff_invitation_accepted': 'Accepted a staff invitation',
    'staff_access_updated': 'Updated staff roles or access',
}


def _account_name(user):
    try:
        profile = user.profile
    except AccountProfile.DoesNotExist:
        profile = None
    if profile is not None:
        return profile.full_name
    return user.get_full_name().strip() or user.get_username()


def _recent_staff_activity(hospital):
    activities = StaffAuditLog.objects.filter(
        hospital=hospital,
        action__in=STAFF_ACTIVITY_LABELS,
    ).select_related(
        'actor__profile',
        'target_user__profile',
    ).order_by('-created_at')[:8]

    return [
        {
            'id': str(activity.id),
            'action': activity.action,
            'summary': STAFF_ACTIVITY_LABELS[activity.action],
            'actor': _account_name(activity.actor),
            'target': _account_name(activity.target_user) if activity.target_user else None,
            'created_at': activity.created_at,
        }
        for activity in activities
    ]


class HospitalDashboardSummaryView(APIView):
    permission_classes = [IsAuthenticated, IsHospitalReceptionStaff]

    def get(self, request):
        membership = request.hospital_membership
        hospital = membership.hospital
        roles = list(
            membership.role_assignments.order_by('role').values_list('role', flat=True)
        )
        response_data = {
            'welcome_name': _account_name(request.user),
            'today': timezone.localdate(),
            'roles': roles,
            'hospital': {
                'id': str(hospital.id),
                'name': hospital.name,
                'code': hospital.hospital_code,
                'email': hospital.email,
                'phone': hospital.phone,
                'address': hospital.address,
                'village': hospital.village,
                'district': hospital.district,
                'state': hospital.state,
                'pincode': hospital.pincode,
                'status': hospital.status,
            },
            'staff_summary': None,
            'recent_activity': [],
        }

        if HospitalMembership.Role.HOSPITAL_ADMIN not in roles:
            return Response(response_data)

        staff_memberships = HospitalMembership.objects.filter(
            hospital=hospital,
        ).exclude(
            status__in=(
                HospitalMembership.Status.PENDING_REVIEW,
                HospitalMembership.Status.DECLINED,
            )
        )
        counts = staff_memberships.aggregate(
            total=Count('id', distinct=True),
            active=Count(
                'id',
                filter=Q(
                    status=HospitalMembership.Status.ACTIVE,
                    user__is_active=True,
                ),
                distinct=True,
            ),
            inactive=Count(
                'id',
                filter=(
                    Q(status=HospitalMembership.Status.SUSPENDED)
                    | Q(
                        status=HospitalMembership.Status.ACTIVE,
                        user__is_active=False,
                    )
                ),
                distinct=True,
            ),
            doctors=Count(
                'id',
                filter=Q(role_assignments__role=HospitalMembership.Role.DOCTOR),
                distinct=True,
            ),
            receptionists=Count(
                'id',
                filter=Q(role_assignments__role=HospitalMembership.Role.RECEPTIONIST),
                distinct=True,
            ),
        )
        now = timezone.now()
        counts['pending_invitations'] = StaffInvitation.objects.filter(
            membership__hospital=hospital,
            status=StaffInvitation.Status.PENDING,
            expires_at__gt=now,
        ).count()

        response_data['staff_summary'] = counts
        response_data['recent_activity'] = _recent_staff_activity(hospital)
        return Response(response_data)
