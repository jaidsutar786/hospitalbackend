import logging
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.core.mail import send_mail
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.models import Count, Prefetch, Q
from django.shortcuts import get_object_or_404
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.fields import UUIDField
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken

from core.models import (
    AccountProfile,
    Hospital,
    HospitalMembership,
    MembershipRole,
)
from core.permissions import IsPlatformAdmin
from core.serializers import (
    AccountProfileSerializer,
    HospitalAdminSerializer,
    HospitalApplicationSerializer,
    HospitalStatusActionSerializer,
    LoginSerializer,
    PasswordResetConfirmSerializer,
    PasswordResetRequestSerializer,
    PlatformUserSerializer,
    RegistrationSerializer,
)

logger = logging.getLogger(__name__)
User = get_user_model()


def account_payload(user):
    if user.is_superuser:
        return {
            'id': str(user.pk),
            'full_name': user.get_full_name().strip() or user.username,
            'username': user.username,
            'email': user.email,
            'mobile': '',
            'is_verified': True,
            'is_superuser': True,
            'role': 'platform_admin',
        }
    return AccountProfileSerializer(user.profile).data


class RegisterView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = RegistrationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        name_parts = values['full_name'].split(maxsplit=1)

        try:
            with transaction.atomic():
                user = User.objects.create_user(
                    username=values['username'],
                    email=values['email'],
                    password=values['password'],
                    first_name=name_parts[0],
                    last_name=name_parts[1] if len(name_parts) > 1 else '',
                )
                AccountProfile.objects.create(
                    user=user,
                    username=values['username'],
                    email=values['email'],
                    full_name=values['full_name'],
                    mobile=values['mobile'],
                )
        except IntegrityError as error:
            raise serializers.ValidationError(
                {'detail': 'An account with this email or username already exists.'}
            ) from error

        return Response(account_payload(user), status=status.HTTP_201_CREATED)


class LoginView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = LoginSerializer(
            data=request.data,
            context={'request': request},
        )
        serializer.is_valid(raise_exception=True)
        user = serializer.validated_data['user']
        refresh = RefreshToken.for_user(user)
        response = Response({
            'access': str(refresh.access_token),
            'user': account_payload(user),
        })
        response.set_cookie(
            settings.AUTH_REFRESH_COOKIE_NAME,
            str(refresh),
            max_age=int(settings.SIMPLE_JWT['REFRESH_TOKEN_LIFETIME'].total_seconds()),
            httponly=True,
            secure=not settings.DEBUG,
            samesite=settings.AUTH_REFRESH_COOKIE_SAMESITE,
            path=settings.AUTH_REFRESH_COOKIE_PATH,
        )
        return response


class RefreshAccessTokenView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        raw_token = request.COOKIES.get(settings.AUTH_REFRESH_COOKIE_NAME)
        if not raw_token:
            return Response(
                {'detail': 'Your session has expired. Sign in again.'},
                status=status.HTTP_401_UNAUTHORIZED,
            )
        try:
            refresh = RefreshToken(raw_token)
            user = User.objects.get(
                pk=refresh['user_id'],
                is_active=True,
            )
        except (TokenError, User.DoesNotExist, KeyError) as error:
            raise serializers.ValidationError(
                {'detail': 'Your session has expired. Sign in again.'}
            ) from error

        if not hasattr(user, 'profile') and not user.is_superuser:
            raise serializers.ValidationError(
                {'detail': 'This account is not set up for MediRecord.'}
            )

        refresh.blacklist()
        replacement = RefreshToken.for_user(user)
        response = Response({'access': str(replacement.access_token)})
        response.set_cookie(
            settings.AUTH_REFRESH_COOKIE_NAME,
            str(replacement),
            max_age=int(settings.SIMPLE_JWT['REFRESH_TOKEN_LIFETIME'].total_seconds()),
            httponly=True,
            secure=not settings.DEBUG,
            samesite=settings.AUTH_REFRESH_COOKIE_SAMESITE,
            path=settings.AUTH_REFRESH_COOKIE_PATH,
        )
        return response


class LogoutView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        raw_token = request.COOKIES.get(settings.AUTH_REFRESH_COOKIE_NAME)
        if raw_token:
            try:
                RefreshToken(raw_token).blacklist()
            except TokenError as error:
                raise serializers.ValidationError(
                    {'detail': 'The refresh token is invalid or expired.'}
                ) from error

        response = Response(status=status.HTTP_205_RESET_CONTENT)
        response.delete_cookie(
            settings.AUTH_REFRESH_COOKIE_NAME,
            path=settings.AUTH_REFRESH_COOKIE_PATH,
            samesite=settings.AUTH_REFRESH_COOKIE_SAMESITE,
        )
        return response


class CurrentAccountView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not hasattr(request.user, 'profile') and not request.user.is_superuser:
            return Response(
                {'detail': 'This account is not set up for MediRecord.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response(account_payload(request.user))


class HospitalApplicationView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not hasattr(request.user, 'profile'):
            return Response([])
        applications = Hospital.objects.filter(created_by=request.user).order_by('-created_at')
        return Response(HospitalApplicationSerializer(applications, many=True).data)

    def post(self, request):
        if not hasattr(request.user, 'profile'):
            raise ValidationError({'detail': 'A MediRecord account profile is required.'})

        serializer = HospitalApplicationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            hospital = serializer.save(created_by=request.user)
            membership = HospitalMembership.objects.create(
                hospital=hospital,
                user=request.user,
                status=HospitalMembership.Status.PENDING_REVIEW,
            )
            MembershipRole.objects.create(
                membership=membership,
                role=HospitalMembership.Role.HOSPITAL_ADMIN,
            )
        return Response(
            HospitalApplicationSerializer(hospital).data,
            status=status.HTTP_201_CREATED,
        )


class PlatformOverviewView(APIView):
    permission_classes = [IsPlatformAdmin]

    def get(self, request):
        hospital_counts = {
            item['status']: item['count']
            for item in Hospital.objects.values('status').annotate(count=Count('id'))
        }
        return Response({
            'hospitals_total': sum(hospital_counts.values()),
            'hospitals_pending': hospital_counts.get(Hospital.Status.PENDING, 0),
            'hospitals_approved': hospital_counts.get(Hospital.Status.APPROVED, 0),
            'hospitals_suspended': hospital_counts.get(Hospital.Status.SUSPENDED, 0),
            'accounts_total': AccountProfile.objects.count(),
            'memberships_total': HospitalMembership.objects.count(),
        })


class PlatformHospitalListView(APIView):
    permission_classes = [IsPlatformAdmin]

    def get(self, request):
        hospitals = Hospital.objects.select_related(
            'created_by__profile',
            'reviewed_by',
        ).order_by('-created_at')
        requested_status = request.query_params.get('status', '').strip()
        if requested_status and requested_status != 'all':
            valid_statuses = {value for value, _label in Hospital.Status.choices}
            if requested_status not in valid_statuses:
                raise ValidationError({'status': 'Choose a valid hospital status.'})
            hospitals = hospitals.filter(status=requested_status)
        return Response(HospitalAdminSerializer(hospitals, many=True).data)


class PlatformHospitalActionView(APIView):
    permission_classes = [IsPlatformAdmin]

    def post(self, request, hospital_id):
        serializer = HospitalStatusActionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        action = serializer.validated_data['action']
        note = serializer.validated_data.get('note', '').strip()

        with transaction.atomic():
            hospital = get_object_or_404(
                Hospital.objects.select_for_update(of=('self',)).select_related('created_by__profile'),
                pk=hospital_id,
            )
            transitions = {
                'approve': (Hospital.Status.PENDING, Hospital.Status.APPROVED),
                'reject': (Hospital.Status.PENDING, Hospital.Status.REJECTED),
                'suspend': (Hospital.Status.APPROVED, Hospital.Status.SUSPENDED),
                'activate': (Hospital.Status.SUSPENDED, Hospital.Status.APPROVED),
            }
            expected_status, next_status = transitions[action]
            if hospital.status != expected_status:
                raise ValidationError({
                    'action': f'Cannot {action} a hospital with status "{hospital.status}".'
                })

            hospital.status = next_status
            hospital.review_note = note
            hospital.reviewed_by = request.user
            hospital.reviewed_at = timezone.now()
            hospital.save(update_fields=(
                'status',
                'review_note',
                'reviewed_by',
                'reviewed_at',
                'updated_at',
            ))

            if action == 'approve':
                HospitalMembership.objects.filter(
                    hospital=hospital,
                    role_assignments__role=HospitalMembership.Role.HOSPITAL_ADMIN,
                    status=HospitalMembership.Status.PENDING_REVIEW,
                ).update(
                    status=HospitalMembership.Status.ACTIVE,
                    joined_at=timezone.now(),
                    updated_at=timezone.now(),
                )
            elif action == 'reject':
                HospitalMembership.objects.filter(
                    hospital=hospital,
                    status=HospitalMembership.Status.PENDING_REVIEW,
                ).update(
                    status=HospitalMembership.Status.DECLINED,
                    updated_at=timezone.now(),
                )

        hospital.refresh_from_db()
        return Response(HospitalAdminSerializer(hospital).data)


class MyHospitalMembershipsView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if request.user.is_superuser:
            return Response([])
        memberships = HospitalMembership.objects.filter(
            user=request.user,
        ).select_related('hospital').prefetch_related('role_assignments').order_by('hospital__name')
        return Response([
            {
                'id': str(membership.id),
                'hospital_id': str(membership.hospital_id),
                'hospital_name': membership.hospital.name,
                'hospital_code': membership.hospital.hospital_code,
                'hospital_status': membership.hospital.status,
                'status': membership.status,
                'roles': list(
                    membership.role_assignments.order_by('role').values_list('role', flat=True)
                ),
                'active': (
                    membership.status == HospitalMembership.Status.ACTIVE
                    and membership.hospital.status == Hospital.Status.APPROVED
                ),
            }
            for membership in memberships
        ])


class PlatformUserListView(APIView):
    permission_classes = [IsPlatformAdmin]

    def get(self, request):
        membership_rows = HospitalMembership.objects.select_related('hospital').prefetch_related(
            'role_assignments'
        ).order_by('hospital__name')
        profiles = AccountProfile.objects.select_related('user').prefetch_related(
            Prefetch('user__hospital_memberships', queryset=membership_rows)
        ).exclude(
            user__is_superuser=True
        ).order_by('full_name')
        membership_filters = {}
        hospital_id = request.query_params.get('hospital_id', '').strip()
        if hospital_id:
            membership_filters['user__hospital_memberships__hospital_id'] = (
                UUIDField().run_validation(hospital_id)
            )

        role = request.query_params.get('role', '').strip()
        if role:
            valid_roles = {value for value, _label in HospitalMembership.Role.choices}
            if role not in valid_roles:
                raise ValidationError({'role': 'Choose a valid hospital role.'})
            membership_filters['user__hospital_memberships__role_assignments__role'] = role

        membership_status = request.query_params.get('membership_status', '').strip()
        if membership_status:
            valid_statuses = {value for value, _label in HospitalMembership.Status.choices}
            if membership_status not in valid_statuses:
                raise ValidationError({'membership_status': 'Choose a valid access status.'})
            membership_filters['user__hospital_memberships__status'] = membership_status

        if membership_filters:
            profiles = profiles.filter(**membership_filters)

        search = request.query_params.get('search', '').strip()
        if search:
            profiles = profiles.filter(
                Q(full_name__icontains=search)
                | Q(username__icontains=search)
                | Q(email__icontains=search)
                | Q(mobile__icontains=search)
                | Q(user__hospital_memberships__hospital__name__icontains=search)
                | Q(user__hospital_memberships__hospital__hospital_code__icontains=search)
            ).distinct()
        return Response(PlatformUserSerializer(profiles, many=True).data)

    def patch(self, request, profile_id):
        profile = get_object_or_404(
            AccountProfile.objects.select_related('user'),
            pk=profile_id,
        )
        serializer = PlatformUserSerializer(profile, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)


@api_view(['POST'])
@permission_classes([AllowAny])
def password_reset_request(request):
    serializer = PasswordResetRequestSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    email = serializer.validated_data['email'].strip().lower()
    user = User.objects.filter(email__iexact=email, is_active=True).first()

    if user:
        uid = urlsafe_base64_encode(force_bytes(user.pk))
        token = default_token_generator.make_token(user)
        reset_url = (
            f'{settings.FRONTEND_BASE_URL}/reset-password?'
            f'{urlencode({"uid": uid, "token": token})}'
        )
        send_mail(
            subject='Reset your MediRecord password',
            message=(
                'Use this link to reset your MediRecord password. '
                f'This single-use link expires automatically: {reset_url}'
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[user.email],
            fail_silently=False,
        )

    return Response({
        'detail': 'If an account exists for that email, reset instructions have been sent.'
    })


@api_view(['POST'])
@permission_classes([AllowAny])
def password_reset_confirm(request):
    serializer = PasswordResetConfirmSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    user = serializer.validated_data['user']
    user.set_password(serializer.validated_data['new_password'])
    user.save(update_fields=['password'])
    return Response({'detail': 'Your password has been reset.'})


@api_view(['GET'])
@permission_classes([AllowAny])
def health_check(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1')
            cursor.fetchone()
    except DatabaseError:
        logger.exception('Database health check failed.')
        return Response(
            {'status': 'error', 'database': 'unavailable'},
            status=503,
        )

    return Response({'status': 'ok', 'database': 'connected'})
