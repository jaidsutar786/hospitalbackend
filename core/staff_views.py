import hashlib
import secrets
from datetime import timedelta
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.fields import UUIDField
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.models import (
    AccountProfile,
    Hospital,
    HospitalMembership,
    MembershipRole,
    StaffAuditLog,
    StaffInvitation,
)
from core.permissions import IsHospitalAdmin
from core.serializers import (
    StaffInvitationAcceptSerializer,
    StaffInvitationCreateSerializer,
    StaffMembershipSerializer,
    StaffMembershipUpdateSerializer,
)

User = get_user_model()
INVITATION_LIFETIME = timedelta(hours=72)


def _invitation_link(invitation, raw_token):
    return (
        f'{settings.FRONTEND_BASE_URL}/activate-invitation?'
        f'{urlencode({"invitation_id": invitation.id, "token": raw_token})}'
    )


def _send_invitation(invitation, raw_token, invited_by=None):
    profile = invitation.membership.user.profile
    inviter = f'{invited_by.profile.full_name} invited you to join ' if invited_by else 'You are invited to join '
    send_mail(
        subject=f'Invitation to join {invitation.membership.hospital.name} on MediRecord',
        message=(
            f'{inviter}{invitation.membership.hospital.name} on MediRecord. '
            'Set your password and activate access using this one-time link, '
            f'which expires in 72 hours: {_invitation_link(invitation, raw_token)}'
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[profile.email],
        fail_silently=False,
    )


class SelectHospitalView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        hospital_id = UUIDField().run_validation(request.data.get('hospital_id'))
        membership = get_object_or_404(
            HospitalMembership.objects.select_related('hospital').prefetch_related('role_assignments'),
            user=request.user,
            hospital_id=hospital_id,
            status=HospitalMembership.Status.ACTIVE,
            hospital__status=Hospital.Status.APPROVED,
        )
        return Response({
            'hospital_id': str(membership.hospital_id),
            'hospital_name': membership.hospital.name,
            'hospital_code': membership.hospital.hospital_code,
            'roles': list(
                membership.role_assignments.order_by('role').values_list('role', flat=True)
            ),
        })


class StaffView(APIView):
    permission_classes = [IsHospitalAdmin]

    def get(self, request):
        memberships = HospitalMembership.objects.filter(
            hospital=request.hospital_membership.hospital,
        ).select_related('user__profile').prefetch_related(
            'role_assignments',
            'invitation',
        ).exclude(status=HospitalMembership.Status.PENDING_REVIEW).order_by(
            'user__profile__full_name',
        )
        search = request.query_params.get('search', '').strip()
        if search:
            memberships = memberships.filter(
                Q(user__profile__full_name__icontains=search)
                | Q(user__profile__username__icontains=search)
                | Q(user__profile__email__icontains=search)
                | Q(user__profile__mobile__icontains=search)
            )

        role = request.query_params.get('role', '').strip()
        if role:
            valid_roles = {value for value, _label in HospitalMembership.Role.choices}
            if role not in valid_roles:
                raise ValidationError({'role': 'Choose a valid staff role.'})
            memberships = memberships.filter(role_assignments__role=role).distinct()

        member_status = request.query_params.get('status', '').strip()
        if member_status:
            valid_statuses = {value for value, _label in HospitalMembership.Status.choices}
            if member_status not in valid_statuses:
                raise ValidationError({'status': 'Choose a valid membership status.'})
            memberships = memberships.filter(status=member_status)

        try:
            page = max(1, int(request.query_params.get('page', '1')))
            page_size = min(100, max(1, int(request.query_params.get('page_size', '25'))))
        except ValueError as error:
            raise ValidationError({'page': 'Page and page size must be integers.'}) from error
        total = memberships.count()
        start = (page - 1) * page_size
        rows = memberships[start:start + page_size]
        return Response({
            'results': StaffMembershipSerializer(rows, many=True).data,
            'count': total,
            'page': page,
            'page_size': page_size,
        })

    def post(self, request):
        serializer = StaffInvitationCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        hospital = request.hospital_membership.hospital

        try:
            with transaction.atomic():
                profile = values['existing_profile']
                if profile:
                    user = profile.user
                else:
                    name_parts = values['full_name'].split(maxsplit=1)
                    user = User.objects.create_user(
                        username=values['username'],
                        email=values['email'],
                        password=None,
                        first_name=name_parts[0],
                        last_name=name_parts[1] if len(name_parts) > 1 else '',
                        is_active=False,
                    )
                    user.set_unusable_password()
                    user.save(update_fields=('password',))
                    profile = AccountProfile.objects.create(
                        user=user,
                        username=values['username'],
                        email=values['email'],
                        full_name=values['full_name'],
                        mobile=values['mobile'],
                    )

                if HospitalMembership.objects.filter(hospital=hospital, user=user).exists():
                    raise ValidationError({
                        'email': 'This account already has a membership for this hospital. Edit its existing staff record.'
                    })

                membership = HospitalMembership.objects.create(
                    hospital=hospital,
                    user=user,
                    status=HospitalMembership.Status.INVITED,
                )
                for role in values['roles']:
                    MembershipRole.objects.create(membership=membership, role=role)

                raw_token = secrets.token_urlsafe(32)
                invitation = StaffInvitation.objects.create(
                    membership=membership,
                    token_hash=hashlib.sha256(raw_token.encode('utf-8')).hexdigest(),
                    invited_by=request.user,
                    expires_at=timezone.now() + INVITATION_LIFETIME,
                )
                _send_invitation(invitation, raw_token, request.user)
                StaffAuditLog.objects.create(
                    hospital=hospital,
                    actor=request.user,
                    target_user=user,
                    action='staff_invited',
                    details={'roles': values['roles']},
                )
        except IntegrityError as error:
            raise ValidationError({
                'detail': 'The account or hospital membership already exists.'
            }) from error

        membership = HospitalMembership.objects.select_related(
            'user__profile',
        ).prefetch_related('role_assignments', 'invitation').get(pk=membership.pk)
        return Response(StaffMembershipSerializer(membership).data, status=status.HTTP_201_CREATED)


class StaffDetailView(APIView):
    permission_classes = [IsHospitalAdmin]

    def get_membership(self, request, membership_id):
        return get_object_or_404(
            HospitalMembership.objects.select_related('user__profile').prefetch_related(
                'role_assignments',
                'invitation',
            ),
            pk=membership_id,
            hospital=request.hospital_membership.hospital,
        )

    def get(self, request, membership_id):
        return Response(StaffMembershipSerializer(self.get_membership(request, membership_id)).data)

    def patch(self, request, membership_id):
        membership = self.get_membership(request, membership_id)
        serializer = StaffMembershipUpdateSerializer(
            membership,
            data=request.data,
            partial=True,
        )
        serializer.is_valid(raise_exception=True)
        old_roles = list(membership.role_assignments.values_list('role', flat=True))
        old_status = membership.status
        with transaction.atomic():
            membership = serializer.save()
            new_roles = list(membership.role_assignments.values_list('role', flat=True))
            if old_roles != new_roles or old_status != membership.status:
                StaffAuditLog.objects.create(
                    hospital=membership.hospital,
                    actor=request.user,
                    target_user=membership.user,
                    action='staff_access_updated',
                    details={
                        'previous_roles': old_roles,
                        'roles': new_roles,
                        'previous_status': old_status,
                        'status': membership.status,
                    },
                )
        return Response(StaffMembershipSerializer(membership).data)


class StaffInvitationListView(APIView):
    permission_classes = [IsHospitalAdmin]

    def post(self, request):
        return StaffView().post(request)

    def get(self, request):
        invitations = StaffInvitation.objects.filter(
            membership__hospital=request.hospital_membership.hospital,
        ).select_related('membership__user__profile').prefetch_related(
            'membership__role_assignments',
        ).order_by('-created_at')
        expired = invitations.filter(
            status=StaffInvitation.Status.PENDING,
            expires_at__lte=timezone.now(),
        )
        expired.update(status=StaffInvitation.Status.EXPIRED, updated_at=timezone.now())
        return Response([
            {
                'id': str(invitation.id),
                'membership_id': str(invitation.membership_id),
                'full_name': invitation.membership.user.profile.full_name,
                'email': invitation.membership.user.profile.email,
                'roles': list(
                    invitation.membership.role_assignments.order_by('role').values_list('role', flat=True)
                ),
                'status': invitation.status,
                'expires_at': invitation.expires_at,
                'created_at': invitation.created_at,
            }
            for invitation in invitations
        ])


class StaffInvitationActionView(APIView):
    permission_classes = [IsHospitalAdmin]

    def post(self, request):
        invitation_id = UUIDField().run_validation(request.data.get('invitation_id'))
        action = request.data.get('action')
        if not isinstance(action, str) or action not in {'resend', 'revoke'}:
            raise ValidationError({'action': 'Choose resend or revoke.'})
        with transaction.atomic():
            invitation = get_object_or_404(
                StaffInvitation.objects.select_for_update(of=('self',)).select_related(
                    'membership__hospital',
                    'membership__user__profile',
                ),
                pk=invitation_id,
                membership__hospital=request.hospital_membership.hospital,
            )
            if invitation.status == StaffInvitation.Status.ACCEPTED:
                raise ValidationError({'detail': 'Accepted invitations cannot be changed.'})
            if action == 'revoke':
                if invitation.status != StaffInvitation.Status.PENDING:
                    raise ValidationError({'detail': 'Only pending invitations can be revoked.'})
                invitation.status = StaffInvitation.Status.REVOKED
                invitation.membership.status = HospitalMembership.Status.DECLINED
                invitation.membership.save(update_fields=('status', 'updated_at'))
            else:
                raw_token = secrets.token_urlsafe(32)
                invitation.token_hash = hashlib.sha256(raw_token.encode('utf-8')).hexdigest()
                invitation.status = StaffInvitation.Status.PENDING
                invitation.expires_at = timezone.now() + INVITATION_LIFETIME
                invitation.membership.status = HospitalMembership.Status.INVITED
                invitation.membership.save(update_fields=('status', 'updated_at'))
                _send_invitation(invitation, raw_token)
            invitation.save(update_fields=('token_hash', 'status', 'expires_at', 'updated_at'))
            StaffAuditLog.objects.create(
                hospital=invitation.membership.hospital,
                actor=request.user,
                target_user=invitation.membership.user,
                action={
                    'resend': 'invitation_resent',
                    'revoke': 'invitation_revoked',
                }[action],
                details={'invitation_id': str(invitation.id)},
            )
        return Response({'id': str(invitation.id), 'status': invitation.status})


class StaffInvitationAcceptView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = StaffInvitationAcceptSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        invitation = serializer.validated_data['invitation']
        membership = invitation.membership
        user = membership.user
        if membership.hospital.status != Hospital.Status.APPROVED:
            raise ValidationError({'detail': 'This hospital is not currently accepting staff.'})

        with transaction.atomic():
            invitation = StaffInvitation.objects.select_for_update().select_related(
                'membership__hospital',
                'membership__user',
            ).get(pk=invitation.pk)
            if (
                invitation.status != StaffInvitation.Status.PENDING
                or invitation.expires_at <= timezone.now()
            ):
                raise ValidationError({'detail': 'This invitation is invalid or expired.'})
            supplied_hash = hashlib.sha256(
                serializer.validated_data['token'].encode('utf-8')
            ).hexdigest()
            if not secrets.compare_digest(supplied_hash, invitation.token_hash):
                raise ValidationError({'detail': 'This invitation is invalid or expired.'})
            if not user.is_active:
                user.set_password(serializer.validated_data['new_password'])
                user.is_active = True
                user.save(update_fields=('password', 'is_active'))
            membership.status = HospitalMembership.Status.ACTIVE
            membership.joined_at = timezone.now()
            membership.save(update_fields=('status', 'joined_at', 'updated_at'))
            invitation.status = StaffInvitation.Status.ACCEPTED
            invitation.accepted_at = timezone.now()
            invitation.save(update_fields=('status', 'accepted_at', 'updated_at'))
            StaffAuditLog.objects.create(
                hospital=membership.hospital,
                actor=user,
                target_user=user,
                action='staff_invitation_accepted',
                details={'membership_id': str(membership.id)},
            )
        return Response({
            'detail': 'Your MediRecord staff access is active. You can now sign in.'
        })
