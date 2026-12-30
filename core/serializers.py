import hashlib
import hmac
import os
from decimal import Decimal
from pathlib import PurePosixPath

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import RegexValidator
from django.utils import timezone
from PIL import Image, UnidentifiedImageError
from rest_framework import serializers

from core.models import (
    AccountProfile,
    Hospital,
    HospitalMembership,
    MembershipRole,
    Patient,
    PatientDocument,
    Prescription,
    PrescriptionItem,
    StaffInvitation,
    Visit,
)

User = get_user_model()


class AccountProfileSerializer(serializers.ModelSerializer):
    is_superuser = serializers.BooleanField(source='user.is_superuser', read_only=True)
    role = serializers.SerializerMethodField()

    class Meta:
        model = AccountProfile
        fields = (
            'id',
            'full_name',
            'username',
            'email',
            'mobile',
            'is_verified',
            'is_superuser',
            'role',
        )

    def get_role(self, profile):
        return 'platform_admin' if profile.user.is_superuser else 'hospital_user'


class HospitalApplicationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Hospital
        fields = (
            'id',
            'hospital_code',
            'name',
            'registration_number',
            'phone',
            'email',
            'address',
            'village',
            'district',
            'state',
            'pincode',
            'status',
            'review_note',
            'created_at',
            'reviewed_at',
        )
        read_only_fields = ('id', 'hospital_code', 'status', 'review_note', 'created_at', 'reviewed_at')


class HospitalAdminSerializer(serializers.ModelSerializer):
    owner_name = serializers.CharField(source='created_by.profile.full_name', read_only=True)
    owner_email = serializers.EmailField(source='created_by.email', read_only=True)
    owner_mobile = serializers.CharField(source='created_by.profile.mobile', read_only=True)

    class Meta:
        model = Hospital
        fields = (
            'id',
            'hospital_code',
            'name',
            'registration_number',
            'phone',
            'email',
            'address',
            'village',
            'district',
            'state',
            'pincode',
            'status',
            'review_note',
            'owner_name',
            'owner_email',
            'owner_mobile',
            'created_at',
            'reviewed_at',
        )


class HospitalLogoSerializer(serializers.ModelSerializer):
    logo_url = serializers.SerializerMethodField()

    class Meta:
        model = Hospital
        fields = (
            'id',
            'name',
            'address',
            'village',
            'district',
            'state',
            'pincode',
            'phone',
            'email',
            'logo_url',
        )

    def get_logo_url(self, hospital):
        if not hospital.logo:
            return None
        url = hospital.logo.url
        request = self.context.get('request')
        return request.build_absolute_uri(url) if request else url


class HospitalLogoUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = Hospital
        fields = ('logo',)

    def validate(self, attrs):
        if set(self.initial_data) != {'logo'}:
            raise serializers.ValidationError({
                'detail': 'Upload only the hospital logo through this endpoint.'
            })
        return attrs

    def update(self, instance, validated_data):
        previous_logo_name = instance.logo.name if instance.logo else ''
        instance.logo = validated_data['logo']
        instance.save(update_fields=('logo', 'updated_at'))
        if previous_logo_name and previous_logo_name != instance.logo.name:
            instance.logo.storage.delete(previous_logo_name)
        return instance


class PatientDocumentUploadSerializer(serializers.Serializer):
    file = serializers.FileField(write_only=True)
    visit_id = serializers.UUIDField(required=False, allow_null=True)

    def validate_file(self, upload):
        if upload.size > 10 * 1024 * 1024:
            raise serializers.ValidationError('Patient documents must be 10 MB or smaller.')

        filename = PurePosixPath(str(upload.name).replace('\\', '/')).name
        extension = os.path.splitext(filename)[1].lower()
        try:
            header = upload.read(8)
            upload.seek(0)
            if extension == '.pdf' and header.startswith(b'%PDF-'):
                content_type = PatientDocument.ContentType.PDF
            elif extension in {'.jpg', '.jpeg'} and header.startswith(b'\xff\xd8\xff'):
                content_type = PatientDocument.ContentType.JPEG
                self._validate_image(upload, {'JPEG'})
            elif extension == '.png' and header.startswith(b'\x89PNG\r\n\x1a\n'):
                content_type = PatientDocument.ContentType.PNG
                self._validate_image(upload, {'PNG'})
            else:
                raise serializers.ValidationError('Upload a valid PDF, JPEG, or PNG document.')
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as error:
            raise serializers.ValidationError(
                'Upload a valid PDF, JPEG, or PNG document.'
            ) from error
        finally:
            upload.seek(0)

        safe_name = ''.join(
            character for character in filename
            if character.isprintable() and character not in '/\\'
        ).strip()
        if not safe_name:
            safe_name = f'document{extension}'
        self.content_type = content_type
        self.original_filename = safe_name[:255]
        return upload

    @staticmethod
    def _validate_image(upload, allowed_formats):
        with Image.open(upload) as image:
            if image.format not in allowed_formats:
                raise serializers.ValidationError('The file contents do not match its extension.')
            width, height = image.size
            if width > 10000 or height > 10000 or width * height > 40_000_000:
                raise serializers.ValidationError('The image dimensions are too large.')
            image.verify()
        upload.seek(0)


class HospitalStatusActionSerializer(serializers.Serializer):
    action = serializers.ChoiceField(choices=('approve', 'reject', 'suspend', 'activate'))
    note = serializers.CharField(max_length=500, required=False, allow_blank=True)


class StaffInvitationCreateSerializer(serializers.Serializer):
    full_name = serializers.CharField(max_length=200)
    username = serializers.CharField(max_length=150)
    email = serializers.EmailField(max_length=254)
    mobile = serializers.CharField(max_length=20)
    roles = serializers.ListField(
        child=serializers.ChoiceField(
            choices=(
                (HospitalMembership.Role.DOCTOR, HospitalMembership.Role.DOCTOR.label),
                (HospitalMembership.Role.RECEPTIONIST, HospitalMembership.Role.RECEPTIONIST.label),
            )
        ),
        allow_empty=False,
    )

    def validate_full_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Enter the staff member's full name.")
        return value

    def validate_username(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError('Enter a valid username.')
        return value

    def validate_email(self, value):
        value = value.strip().lower()
        profile = AccountProfile.objects.filter(email__iexact=value).select_related('user').first()
        existing_user = User.objects.filter(email__iexact=value).first()
        if existing_user and (not profile or existing_user.pk != profile.user_id):
            raise serializers.ValidationError('This email is already in use.')
        if profile and profile.user.is_superuser:
            raise serializers.ValidationError('Platform administrators cannot be hospital staff.')
        if profile and not profile.user.is_active:
            raise serializers.ValidationError('This account is currently inactive.')
        return value

    def validate_roles(self, roles):
        if len(roles) != len(set(roles)):
            raise serializers.ValidationError('Roles must not contain duplicates.')
        return roles

    def validate(self, attrs):
        profile = AccountProfile.objects.filter(email__iexact=attrs['email']).first()
        if profile and profile.username.casefold() != attrs['username'].casefold():
            raise serializers.ValidationError({
                'username': 'This email already belongs to an account with a different username.'
            })
        if not profile and User.objects.filter(username__iexact=attrs['username']).exists():
            raise serializers.ValidationError({'username': 'This username is already in use.'})
        attrs['existing_profile'] = profile
        return attrs


class StaffMembershipSerializer(serializers.ModelSerializer):
    full_name = serializers.CharField(source='user.profile.full_name', read_only=True)
    username = serializers.CharField(source='user.profile.username', read_only=True)
    email = serializers.EmailField(source='user.profile.email', read_only=True)
    mobile = serializers.CharField(source='user.profile.mobile', read_only=True)
    roles = serializers.SerializerMethodField()
    user_is_active = serializers.BooleanField(source='user.is_active', read_only=True)
    invitation_status = serializers.SerializerMethodField()

    class Meta:
        model = HospitalMembership
        fields = (
            'id',
            'full_name',
            'username',
            'email',
            'mobile',
            'roles',
            'status',
            'user_is_active',
            'invitation_status',
            'joined_at',
            'created_at',
        )

    def get_roles(self, membership):
        return list(membership.role_assignments.order_by('role').values_list('role', flat=True))

    def get_invitation_status(self, membership):
        invitation = getattr(membership, 'invitation', None)
        return invitation.status if invitation else None


class StaffMembershipUpdateSerializer(serializers.Serializer):
    full_name = serializers.CharField(max_length=200, required=False)
    mobile = serializers.CharField(max_length=20, required=False)
    roles = serializers.ListField(
        child=serializers.ChoiceField(
            choices=(
                (HospitalMembership.Role.DOCTOR, HospitalMembership.Role.DOCTOR.label),
                (HospitalMembership.Role.RECEPTIONIST, HospitalMembership.Role.RECEPTIONIST.label),
            )
        ),
        required=False,
        allow_empty=True,
    )
    status = serializers.ChoiceField(
        choices=(
            (HospitalMembership.Status.ACTIVE, HospitalMembership.Status.ACTIVE.label),
            (HospitalMembership.Status.SUSPENDED, HospitalMembership.Status.SUSPENDED.label),
        ),
        required=False,
    )

    def validate_roles(self, roles):
        if len(roles) != len(set(roles)):
            raise serializers.ValidationError('Roles must not contain duplicates.')
        return roles

    def validate(self, attrs):
        membership = self.instance
        current_roles = set(membership.role_assignments.values_list('role', flat=True))
        admin_role = HospitalMembership.Role.HOSPITAL_ADMIN
        is_admin_membership = admin_role in current_roles
        next_roles = set(attrs.get('roles', current_roles - {admin_role}))
        if is_admin_membership:
            next_roles.add(admin_role)
        if not next_roles:
            raise serializers.ValidationError({'roles': 'Assign at least one hospital role.'})
        next_status = attrs.get('status', membership.status)
        if is_admin_membership and next_status != HospitalMembership.Status.ACTIVE:
            raise serializers.ValidationError(
                {'detail': 'Hospital administrators can only be managed by the platform admin.'}
            )
        if next_status == HospitalMembership.Status.ACTIVE and membership.hospital.status != Hospital.Status.APPROVED:
            raise serializers.ValidationError(
                {'status': 'Users can only be activated for an approved hospital.'}
            )
        return attrs

    def save(self, **kwargs):
        membership = self.instance
        profile = membership.user.profile
        for field in ('full_name', 'mobile'):
            if field in self.validated_data:
                setattr(profile, field, self.validated_data[field].strip())
        profile.save()

        roles = self.validated_data.get('roles')
        if roles is not None:
            if membership.role_assignments.filter(
                role=HospitalMembership.Role.HOSPITAL_ADMIN
            ).exists():
                roles = list(set(roles) | {HospitalMembership.Role.HOSPITAL_ADMIN})
            membership.role_assignments.exclude(role__in=roles).delete()
            for role in roles:
                MembershipRole.objects.get_or_create(membership=membership, role=role)

        next_status = self.validated_data.get('status')
        if next_status:
            membership.status = next_status
            membership.joined_at = timezone.now() if next_status == HospitalMembership.Status.ACTIVE else None
            membership.save(update_fields=('status', 'joined_at', 'updated_at'))
        return membership


class StaffInvitationAcceptSerializer(serializers.Serializer):
    invitation_id = serializers.UUIDField()
    token = serializers.CharField(max_length=200, trim_whitespace=False)
    new_password = serializers.CharField(
        required=False,
        allow_blank=False,
        trim_whitespace=False,
        write_only=True,
    )

    def validate(self, attrs):
        try:
            invitation = StaffInvitation.objects.select_related(
                'membership__user',
                'membership__hospital',
            ).get(pk=attrs['invitation_id'])
        except StaffInvitation.DoesNotExist as error:
            raise serializers.ValidationError({'detail': 'This invitation is invalid or expired.'}) from error
        if invitation.status != StaffInvitation.Status.PENDING or invitation.expires_at <= timezone.now():
            raise serializers.ValidationError({'detail': 'This invitation is invalid or expired.'})
        supplied_hash = hashlib.sha256(attrs['token'].encode('utf-8')).hexdigest()
        if not hmac.compare_digest(supplied_hash, invitation.token_hash):
            raise serializers.ValidationError({'detail': 'This invitation is invalid or expired.'})

        user = invitation.membership.user
        if not user.is_active:
            password = attrs.get('new_password')
            if not password:
                raise serializers.ValidationError({'new_password': 'Set a password to activate your account.'})
            try:
                validate_password(password, user)
            except DjangoValidationError as error:
                raise serializers.ValidationError({'new_password': list(error.messages)}) from error
        attrs['invitation'] = invitation
        return attrs


class PlatformMembershipSummarySerializer(serializers.ModelSerializer):
    hospital_id = serializers.UUIDField(read_only=True)
    hospital_name = serializers.CharField(source='hospital.name', read_only=True)
    hospital_code = serializers.CharField(source='hospital.hospital_code', read_only=True)
    roles = serializers.SerializerMethodField()

    class Meta:
        model = HospitalMembership
        fields = ('hospital_id', 'hospital_name', 'hospital_code', 'roles', 'status')

    def get_roles(self, membership):
        return sorted(
            assignment.role
            for assignment in membership.role_assignments.all()
        )


class PlatformUserSerializer(serializers.ModelSerializer):
    is_active = serializers.BooleanField(source='user.is_active', read_only=True)
    memberships = PlatformMembershipSummarySerializer(
        source='user.hospital_memberships',
        many=True,
        read_only=True,
    )

    class Meta:
        model = AccountProfile
        fields = (
            'id',
            'full_name',
            'username',
            'email',
            'mobile',
            'is_active',
            'memberships',
        )
        read_only_fields = ('id', 'username', 'email', 'memberships')

    def validate(self, attrs):
        forbidden_fields = {'is_active', 'is_verified'}.intersection(self.initial_data)
        if forbidden_fields:
            raise serializers.ValidationError({
                field: 'This field cannot be changed through this endpoint.'
                for field in sorted(forbidden_fields)
            })
        return attrs

    def update(self, instance, validated_data):
        for field in ('full_name', 'mobile'):
            if field in validated_data:
                setattr(instance, field, validated_data[field])
        instance.save()
        return instance


class PatientSerializer(serializers.ModelSerializer):
    mobile = serializers.CharField(
        max_length=20,
        validators=[RegexValidator(
            regex=r'^[0-9+().\-\s]+$',
            message='Enter a valid mobile number.',
        )],
    )
    alternate_mobile = serializers.CharField(
        max_length=20,
        required=False,
        allow_blank=True,
        validators=[RegexValidator(
            regex=r'^[0-9+().\-\s]*$',
            message='Enter a valid alternate mobile number.',
        )],
    )
    emergency_contact_number = serializers.CharField(
        max_length=20,
        required=False,
        allow_blank=True,
        validators=[RegexValidator(
            regex=r'^[0-9+().\-\s]*$',
            message='Enter a valid emergency contact number.',
        )],
    )
    pincode = serializers.CharField(
        max_length=10,
        required=False,
        allow_blank=True,
        validators=[RegexValidator(
            regex=r'^[0-9]{6}$',
            message='Enter a valid 6-digit PIN code.',
        )],
    )

    class Meta:
        model = Patient
        fields = (
            'id',
            'patient_number',
            'full_name',
            'date_of_birth',
            'gender',
            'mobile',
            'alternate_mobile',
            'email',
            'blood_group',
            'address',
            'city',
            'state',
            'pincode',
            'emergency_contact_name',
            'emergency_contact_number',
            'is_active',
            'created_at',
            'updated_at',
        )
        read_only_fields = ('id', 'patient_number', 'created_at', 'updated_at')
        extra_kwargs = {
            'full_name': {'required': True},
            'mobile': {'required': True},
            'date_of_birth': {'required': False, 'allow_null': True},
            'gender': {'required': False, 'allow_blank': True},
            'email': {'required': False, 'allow_blank': True},
            'blood_group': {'required': False, 'allow_blank': True},
            'address': {'required': False, 'allow_blank': True},
            'city': {'required': False, 'allow_blank': True},
            'state': {'required': False, 'allow_blank': True},
            'pincode': {'required': False, 'allow_blank': True},
            'emergency_contact_name': {'required': False, 'allow_blank': True},
        }

    def validate_full_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError('Enter the patient’s full name.')
        return value

    def _validate_mobile_digits(self, value, field_name):
        if not value:
            if field_name == 'mobile':
                raise serializers.ValidationError('Enter a mobile number.')
            return value
        digits = ''.join(character for character in value if character.isdigit())
        if not 10 <= len(digits) <= 15:
            raise serializers.ValidationError('Enter a valid mobile number with 10 to 15 digits.')
        return value.strip()

    def validate_mobile(self, value):
        return self._validate_mobile_digits(value, 'mobile')

    def validate_alternate_mobile(self, value):
        return self._validate_mobile_digits(value, 'alternate_mobile')

    def validate_emergency_contact_number(self, value):
        return self._validate_mobile_digits(value, 'emergency_contact_number')

    def validate_date_of_birth(self, value):
        if value and value > timezone.localdate():
            raise serializers.ValidationError('Date of birth cannot be in the future.')
        return value


class VisitSerializer(serializers.ModelSerializer):
    patient_number = serializers.CharField(source='patient.patient_number', read_only=True)
    patient_name = serializers.CharField(source='patient.full_name', read_only=True)
    doctor_name = serializers.CharField(source='assigned_doctor.profile.full_name', read_only=True)
    can_view_clinical = serializers.SerializerMethodField()
    can_edit_clinical = serializers.SerializerMethodField()

    class Meta:
        model = Visit
        fields = (
            'id',
            'visit_number',
            'patient',
            'patient_number',
            'patient_name',
            'assigned_doctor',
            'doctor_name',
            'visit_datetime',
            'status',
            'can_view_clinical',
            'can_edit_clinical',
            'chief_complaint',
            'symptoms',
            'diagnosis',
            'consultation_notes',
            'created_at',
            'updated_at',
        )
        read_only_fields = (
            'id',
            'visit_number',
            'patient',
            'patient_number',
            'patient_name',
            'assigned_doctor',
            'doctor_name',
            'created_at',
            'updated_at',
        )

    def get_can_edit_clinical(self, visit):
        return bool(
            self.context.get('can_view_clinical')
            and self.context.get('viewer_id') == visit.assigned_doctor_id
        )

    def get_can_view_clinical(self, _visit):
        return bool(self.context.get('can_view_clinical'))

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if not self.get_can_view_clinical(instance):
            for name in ('chief_complaint', 'symptoms', 'diagnosis', 'consultation_notes'):
                data.pop(name)
        return data


class VisitCreateSerializer(serializers.Serializer):
    patient_id = serializers.UUIDField()
    assigned_doctor_id = serializers.IntegerField(min_value=1)
    visit_datetime = serializers.DateTimeField(required=False)


class VisitUpdateSerializer(serializers.Serializer):
    assigned_doctor_id = serializers.IntegerField(min_value=1, required=False)
    visit_datetime = serializers.DateTimeField(required=False)
    status = serializers.ChoiceField(choices=Visit.Status.choices, required=False)
    chief_complaint = serializers.CharField(required=False, allow_blank=True)
    symptoms = serializers.CharField(required=False, allow_blank=True)
    diagnosis = serializers.CharField(required=False, allow_blank=True)
    consultation_notes = serializers.CharField(required=False, allow_blank=True)


class VisitClinicalDetailsSerializer(serializers.Serializer):
    chief_complaint = serializers.CharField(required=False, allow_blank=True)
    symptoms = serializers.CharField(required=False, allow_blank=True)
    diagnosis = serializers.CharField(required=False, allow_blank=True)
    consultation_notes = serializers.CharField(required=False, allow_blank=True)


class PrescriptionItemReadSerializer(serializers.ModelSerializer):
    class Meta:
        model = PrescriptionItem
        fields = (
            'id',
            'medicine_name',
            'generic_name',
            'strength',
            'usage_instructions',
            'dosage',
            'route',
            'route_detail',
            'frequency',
            'frequency_detail',
            'duration_value',
            'duration_unit',
            'quantity',
            'quantity_unit',
            'timing_instructions',
            'additional_instructions',
        )


class PrescriptionItemWriteSerializer(serializers.Serializer):
    id = serializers.UUIDField(required=False)
    medicine_name = serializers.CharField(max_length=200)
    generic_name = serializers.CharField(max_length=200, required=False, allow_blank=True)
    strength = serializers.CharField(max_length=100, required=False, allow_blank=True)
    usage_instructions = serializers.CharField(
        max_length=1000,
        required=False,
        allow_blank=True,
    )
    dosage = serializers.CharField(max_length=100, required=False, allow_blank=True)
    route = serializers.ChoiceField(
        choices=PrescriptionItem.Route.choices,
        required=False,
        allow_blank=True,
    )
    route_detail = serializers.CharField(max_length=100, required=False, allow_blank=True)
    frequency = serializers.ChoiceField(
        choices=PrescriptionItem.Frequency.choices,
        required=False,
        allow_blank=True,
    )
    frequency_detail = serializers.CharField(max_length=100, required=False, allow_blank=True)
    duration_value = serializers.IntegerField(
        min_value=1,
        max_value=3650,
        required=False,
        allow_null=True,
    )
    duration_unit = serializers.ChoiceField(
        choices=PrescriptionItem.DurationUnit.choices,
        required=False,
        allow_blank=True,
    )
    quantity = serializers.DecimalField(
        max_digits=10,
        decimal_places=2,
        min_value=Decimal('0.01'),
        required=False,
        allow_null=True,
    )
    quantity_unit = serializers.CharField(max_length=50, required=False, allow_blank=True)
    timing_instructions = serializers.CharField(
        max_length=200,
        required=False,
        allow_blank=True,
    )
    additional_instructions = serializers.CharField(required=False, allow_blank=True)

    def validate(self, attrs):
        for field in ('medicine_name', 'dosage', 'quantity_unit', 'usage_instructions'):
            if field in attrs:
                attrs[field] = attrs[field].strip()
                if not attrs[field]:
                    if field == 'medicine_name':
                        raise serializers.ValidationError({field: 'This field cannot be blank.'})
                    attrs[field] = ''

        if not attrs.get('usage_instructions'):
            structured_fields = ('dosage', 'frequency', 'duration_value', 'duration_unit')
            if not all(attrs.get(field) not in (None, '') for field in structured_fields):
                raise serializers.ValidationError({
                    'usage_instructions': (
                        'Enter how to take the medicine, or provide all structured dosage details.'
                    )
                })
        if (attrs.get('duration_value') is None) != (attrs.get('duration_unit', '') == ''):
            raise serializers.ValidationError({
                'duration_value': 'Duration value and unit must be provided together.'
            })

        route_detail = attrs.get('route_detail', '').strip()
        attrs['route_detail'] = route_detail
        if attrs.get('route') == PrescriptionItem.Route.OTHER and not route_detail:
            raise serializers.ValidationError({
                'route_detail': 'Provide details when choosing Other.'
            })
        if attrs.get('route') not in (None, PrescriptionItem.Route.OTHER) and route_detail:
            raise serializers.ValidationError({
                'route_detail': 'Route details are only valid when route is Other.'
            })

        frequency_detail = attrs.get('frequency_detail', '').strip()
        attrs['frequency_detail'] = frequency_detail
        if attrs.get('frequency') == PrescriptionItem.Frequency.OTHER and not frequency_detail:
            raise serializers.ValidationError({
                'frequency_detail': 'Provide details when choosing Other.'
            })
        if attrs.get('frequency') not in (None, PrescriptionItem.Frequency.OTHER) and frequency_detail:
            raise serializers.ValidationError({
                'frequency_detail': 'Frequency details are only valid when frequency is Other.'
            })
        return attrs


PRESCRIPTION_ITEM_REQUIRED_FIELDS = {
    'medicine_name',
}


def validate_prescription_item_payloads(raw_items, allow_existing_ids):
    allowed_fields = set(PrescriptionItemWriteSerializer().fields)
    for index, item in enumerate(raw_items):
        unknown_fields = set(item) - allowed_fields
        if unknown_fields:
            raise serializers.ValidationError({
                'medicine_items': {
                    index: {'detail': 'Unsupported medicine item fields were provided.'}
                }
            })
        missing_fields = PRESCRIPTION_ITEM_REQUIRED_FIELDS - set(item)
        if missing_fields:
            raise serializers.ValidationError({
                'medicine_items': {
                    index: {
                        field: 'This field is required when adding or replacing a medicine item.'
                        for field in sorted(missing_fields)
                    }
                }
            })
        if not allow_existing_ids and 'id' in item:
            raise serializers.ValidationError({
                'medicine_items': {
                    index: {'id': 'Medicine item IDs are assigned by the server.'}
                }
            })


class PrescriptionCreateSerializer(serializers.Serializer):
    visit_id = serializers.UUIDField()
    general_instructions = serializers.CharField(required=False, allow_blank=True)
    medicine_items = PrescriptionItemWriteSerializer(many=True, allow_empty=False)
    complete_visit = serializers.BooleanField(required=False, default=False)
    clinical_details = VisitClinicalDetailsSerializer(required=False)

    def validate(self, attrs):
        unknown_fields = set(self.initial_data) - set(self.fields)
        if unknown_fields:
            raise serializers.ValidationError({
                'detail': 'Hospital, patient, Doctor, and prescription numbers are derived by the server.'
            })
        if attrs.get('clinical_details') and not attrs.get('complete_visit'):
            raise serializers.ValidationError({
                'clinical_details': 'Clinical details are saved when completing the visit.'
            })
        return attrs

    def validate_medicine_items(self, items):
        raw_items = self.initial_data.get('medicine_items', [])
        validate_prescription_item_payloads(raw_items, allow_existing_ids=False)
        return items


class PrescriptionUpdateSerializer(serializers.Serializer):
    general_instructions = serializers.CharField(required=False, allow_blank=True)
    medicine_items = PrescriptionItemWriteSerializer(many=True, required=False)
    remove_item_ids = serializers.ListField(
        child=serializers.UUIDField(),
        required=False,
        allow_empty=True,
    )
    status = serializers.ChoiceField(choices=Prescription.Status.choices, required=False)
    complete_visit = serializers.BooleanField(required=False, default=False)
    clinical_details = VisitClinicalDetailsSerializer(required=False)

    def validate(self, attrs):
        unknown_fields = set(self.initial_data) - set(self.fields)
        if unknown_fields:
            raise serializers.ValidationError({
                'detail': 'Prescription relationships and numbers cannot be changed.'
            })
        if attrs.get('clinical_details') and not attrs.get('complete_visit'):
            raise serializers.ValidationError({
                'clinical_details': 'Clinical details are saved when completing the visit.'
            })
        item_ids = [
            item['id']
            for item in attrs.get('medicine_items', [])
            if 'id' in item
        ]
        if len(item_ids) != len(set(item_ids)):
            raise serializers.ValidationError({
                'medicine_items': 'A medicine item may appear only once in an update.'
            })
        remove_ids = attrs.get('remove_item_ids', [])
        if len(remove_ids) != len(set(remove_ids)):
            raise serializers.ValidationError({
                'remove_item_ids': 'A medicine item may be removed only once.'
            })
        if set(item_ids).intersection(remove_ids):
            raise serializers.ValidationError({
                'medicine_items': 'An item cannot be updated and removed in the same request.'
            })
        return attrs

    def validate_medicine_items(self, items):
        validate_prescription_item_payloads(
            self.initial_data.get('medicine_items', []),
            allow_existing_ids=True,
        )
        return items


class PrescriptionListFilterSerializer(serializers.Serializer):
    patient_id = serializers.UUIDField(required=False)
    visit_id = serializers.UUIDField(required=False)
    prescription_date = serializers.DateField(required=False)
    prescription_number = serializers.CharField(max_length=32, required=False)
    status = serializers.ChoiceField(choices=Prescription.Status.choices, required=False)


class PrescriptionListSerializer(serializers.ModelSerializer):
    patient_name = serializers.CharField(source='patient.full_name', read_only=True)
    patient_number = serializers.CharField(source='patient.patient_number', read_only=True)
    visit_number = serializers.CharField(source='visit.visit_number', read_only=True)
    prescribing_doctor_name = serializers.CharField(
        source='prescribing_doctor.profile.full_name',
        read_only=True,
    )
    medicine_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Prescription
        fields = (
            'id',
            'prescription_number',
            'prescription_date',
            'status',
            'patient',
            'patient_name',
            'patient_number',
            'visit',
            'visit_number',
            'prescribing_doctor_name',
            'medicine_count',
        )


class PrescriptionDetailSerializer(serializers.ModelSerializer):
    patient_name = serializers.CharField(source='patient.full_name', read_only=True)
    patient_number = serializers.CharField(source='patient.patient_number', read_only=True)
    patient_date_of_birth = serializers.DateField(source='patient.date_of_birth', read_only=True)
    patient_gender = serializers.CharField(source='patient.gender', read_only=True)
    hospital_name = serializers.CharField(source='hospital.name', read_only=True)
    hospital_phone = serializers.CharField(source='hospital.phone', read_only=True)
    hospital_email = serializers.EmailField(source='hospital.email', read_only=True)
    hospital_address = serializers.SerializerMethodField()
    hospital_logo_url = serializers.SerializerMethodField()
    visit_number = serializers.CharField(source='visit.visit_number', read_only=True)
    visit_datetime = serializers.DateTimeField(source='visit.visit_datetime', read_only=True)
    prescribing_doctor_name = serializers.CharField(
        source='prescribing_doctor.profile.full_name',
        read_only=True,
    )
    medicine_items = PrescriptionItemReadSerializer(many=True, read_only=True)
    can_edit = serializers.SerializerMethodField()
    can_cancel = serializers.SerializerMethodField()

    class Meta:
        model = Prescription
        fields = (
            'id',
            'hospital_name',
            'prescription_number',
            'prescription_date',
            'general_instructions',
            'status',
            'cancelled_at',
            'patient',
            'patient_name',
            'patient_number',
            'patient_date_of_birth',
            'patient_gender',
            'hospital_phone',
            'hospital_email',
            'hospital_address',
            'hospital_logo_url',
            'visit',
            'visit_number',
            'visit_datetime',
            'prescribing_doctor',
            'prescribing_doctor_name',
            'medicine_items',
            'can_edit',
            'can_cancel',
            'created_at',
            'updated_at',
        )

    def get_hospital_address(self, prescription):
        hospital = prescription.hospital
        return ', '.join(filter(None, (
            hospital.address.strip(),
            hospital.village.strip(),
            hospital.district.strip(),
            hospital.state.strip(),
            hospital.pincode.strip(),
        )))

    def get_hospital_logo_url(self, prescription):
        hospital = prescription.hospital
        if not hospital.logo:
            return None
        url = hospital.logo.url
        request = self.context.get('request')
        return request.build_absolute_uri(url) if request else url

    def get_can_edit(self, prescription):
        if prescription.status == Prescription.Status.CANCELLED:
            return False
        request = self.context.get('request')
        membership = getattr(request, 'hospital_membership', None)
        if membership is None:
            return False
        roles = set(membership.role_assignments.values_list('role', flat=True))
        if HospitalMembership.Role.RECEPTIONIST in roles:
            return prescription.visit.status == Visit.Status.IN_PROGRESS
        return (
            HospitalMembership.Role.DOCTOR in roles
            and prescription.prescribing_doctor_id == request.user.pk
        )

    def get_can_cancel(self, prescription):
        if prescription.status == Prescription.Status.CANCELLED:
            return False
        request = self.context.get('request')
        membership = getattr(request, 'hospital_membership', None)
        if membership is None:
            return False
        roles = set(membership.role_assignments.values_list('role', flat=True))
        return (
            HospitalMembership.Role.DOCTOR in roles
            and HospitalMembership.Role.RECEPTIONIST not in roles
            and prescription.prescribing_doctor_id == request.user.pk
        )


class PrescriptionMedicineSearchSerializer(serializers.Serializer):
    search = serializers.CharField(max_length=100, required=False, allow_blank=True)


class RegistrationSerializer(serializers.Serializer):
    full_name = serializers.CharField(max_length=200)
    username = serializers.CharField(max_length=150)
    email = serializers.EmailField(max_length=254)
    mobile = serializers.CharField(max_length=20)
    password = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate_full_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError('Enter your full name.')
        return value

    def validate_username(self, value):
        value = value.strip().lower()
        if not value:
            raise serializers.ValidationError('Enter a username.')
        try:
            User._meta.get_field('username').run_validators(value)
        except DjangoValidationError as error:
            raise serializers.ValidationError(error.messages) from error
        if (
            AccountProfile.objects.filter(username__iexact=value).exists()
            or AccountProfile.objects.filter(email__iexact=value).exists()
        ):
            raise serializers.ValidationError('This username is already in use.')
        if (
            User.objects.filter(username__iexact=value).exists()
            or User.objects.filter(email__iexact=value).exists()
        ):
            raise serializers.ValidationError('This username is already in use.')
        return value

    def validate_email(self, value):
        value = value.strip().lower()
        if (
            AccountProfile.objects.filter(email__iexact=value).exists()
            or AccountProfile.objects.filter(username__iexact=value).exists()
        ):
            raise serializers.ValidationError('An account with this email already exists.')
        if (
            User.objects.filter(email__iexact=value).exists()
            or User.objects.filter(username__iexact=value).exists()
        ):
            raise serializers.ValidationError('An account with this email already exists.')
        return value

    def validate_mobile(self, value):
        value = value.strip()
        digit_count = sum(character.isdigit() for character in value)
        if not 10 <= digit_count <= 15:
            raise serializers.ValidationError('Enter a valid mobile number.')
        return value

    def validate(self, attrs):
        names = attrs['full_name'].split(maxsplit=1)
        user = User(
            username=attrs['username'],
            email=attrs['email'],
            first_name=names[0],
            last_name=names[1] if len(names) > 1 else '',
        )
        try:
            validate_password(attrs['password'], user=user)
        except DjangoValidationError as error:
            raise serializers.ValidationError({'password': list(error.messages)}) from error
        return attrs


class LoginSerializer(serializers.Serializer):
    identifier = serializers.CharField(max_length=254, trim_whitespace=True)
    password = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate(self, attrs):
        from django.contrib.auth import authenticate

        request = self.context.get('request')
        user = authenticate(
            request=request,
            username=attrs['identifier'].strip(),
            password=attrs['password'],
        )
        if user is None:
            raise serializers.ValidationError(
                {'detail': 'The username/email or password is incorrect.'}
            )
        if not hasattr(user, 'profile') and not user.is_superuser:
            raise serializers.ValidationError(
                {'detail': 'This account is not set up for MediRecord.'}
            )
        attrs['user'] = user
        return attrs


class PasswordResetRequestSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)


class PasswordResetConfirmSerializer(serializers.Serializer):
    uid = serializers.CharField()
    token = serializers.CharField()
    new_password = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate(self, attrs):
        from django.contrib.auth.tokens import default_token_generator
        from django.utils.encoding import force_str
        from django.utils.http import urlsafe_base64_decode

        from django.contrib.auth import get_user_model

        UserModel = get_user_model()
        try:
            user_id = force_str(urlsafe_base64_decode(attrs['uid']))
            user = UserModel.objects.get(pk=user_id, is_active=True)
        except (
            ValueError,
            TypeError,
            OverflowError,
            UnicodeError,
            UserModel.DoesNotExist,
        ) as error:
            raise serializers.ValidationError(
                {'detail': 'The password reset link is invalid or expired.'}
            ) from error

        if not default_token_generator.check_token(user, attrs['token']):
            raise serializers.ValidationError(
                {'detail': 'The password reset link is invalid or expired.'}
            )

        try:
            validate_password(attrs['new_password'], user=user)
        except DjangoValidationError as error:
            raise serializers.ValidationError(
                {'new_password': list(error.messages)}
            ) from error

        attrs['user'] = user
        return attrs
