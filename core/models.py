import uuid
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator, MinValueValidator
from django.db import models
from django.utils import timezone
from PIL import Image, UnidentifiedImageError
from core.private_storage import PrivateDocumentStorage

private_document_storage = PrivateDocumentStorage()


def hospital_logo_upload_path(instance, filename):
    extension = Path(filename).suffix.lower()
    return f'hospital-logos/{instance.pk}/{uuid.uuid4().hex}{extension}'


def validate_hospital_logo(upload):
    if upload.size > 2 * 1024 * 1024:
        raise ValidationError('Hospital logos must be 2 MB or smaller.')
    try:
        with Image.open(upload) as image:
            if image.format not in {'PNG', 'JPEG', 'WEBP'}:
                raise ValidationError('Upload a PNG, JPEG, or WebP image.')
            width, height = image.size
            if width > 4096 or height > 4096 or width * height > 16_000_000:
                raise ValidationError('Hospital logos must be no larger than 4096 x 4096 pixels.')
            image.verify()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as error:
        raise ValidationError('Upload a valid PNG, JPEG, or WebP image.') from error
    finally:
        upload.seek(0)


class AccountProfile(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='profile',
    )
    email = models.EmailField(max_length=254, unique=True)
    username = models.CharField(max_length=150, unique=True)
    full_name = models.CharField(max_length=200)
    mobile = models.CharField(max_length=20, db_index=True)
    is_verified = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.full_name


class Hospital(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending review'
        APPROVED = 'approved', 'Approved'
        REJECTED = 'rejected', 'Rejected'
        SUSPENDED = 'suspended', 'Suspended'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    hospital_code = models.CharField(max_length=20, unique=True, blank=True)
    name = models.CharField(max_length=200)
    registration_number = models.CharField(max_length=100, blank=True)
    phone = models.CharField(max_length=20)
    email = models.EmailField(max_length=254)
    address = models.TextField()
    village = models.CharField(max_length=150)
    district = models.CharField(max_length=150)
    state = models.CharField(max_length=100)
    pincode = models.CharField(max_length=10)
    logo = models.ImageField(
        upload_to=hospital_logo_upload_path,
        blank=True,
        validators=[
            FileExtensionValidator(('png', 'jpg', 'jpeg', 'webp')),
            validate_hospital_logo,
        ],
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
        db_index=True,
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='hospital_submissions',
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name='reviewed_hospital_submissions',
        null=True,
        blank=True,
    )
    review_note = models.CharField(max_length=500, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        if not self.hospital_code:
            self.hospital_code = f'MR-{uuid.uuid4().hex[:10].upper()}'
        super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.hospital_code} - {self.name}'


class HospitalMembership(models.Model):
    class Role(models.TextChoices):
        HOSPITAL_ADMIN = 'hospital_admin', 'Hospital Admin'
        DOCTOR = 'doctor', 'Doctor'
        RECEPTIONIST = 'receptionist', 'Receptionist'

    class Status(models.TextChoices):
        PENDING_REVIEW = 'pending_review', 'Pending hospital approval'
        INVITED = 'invited', 'Access pending'
        ACTIVE = 'active', 'Active'
        SUSPENDED = 'suspended', 'Suspended'
        DECLINED = 'declined', 'Declined'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    hospital = models.ForeignKey(
        Hospital,
        on_delete=models.CASCADE,
        related_name='memberships',
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='hospital_memberships',
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.INVITED,
        db_index=True,
    )
    joined_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=('hospital', 'user'),
                name='core_unique_hospital_membership',
            ),
        ]
        indexes = [
            models.Index(fields=('hospital', 'status'), name='core_hmember_hosp_status'),
            models.Index(fields=('user', 'status'), name='core_hmember_user_status'),
        ]

    def __str__(self):
        return f'{self.user_id} - {self.hospital_id}'

    @property
    def role(self):
        assignment = self.role_assignments.order_by('role').first()
        return assignment.role if assignment else None


class MembershipRole(models.Model):
    membership = models.ForeignKey(
        HospitalMembership,
        on_delete=models.CASCADE,
        related_name='role_assignments',
    )
    role = models.CharField(max_length=30, choices=HospitalMembership.Role.choices)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=('membership', 'role'),
                name='core_unique_membership_role',
            ),
        ]

    def __str__(self):
        return f'{self.membership_id} - {self.role}'


class StaffInvitation(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        ACCEPTED = 'accepted', 'Accepted'
        EXPIRED = 'expired', 'Expired'
        REVOKED = 'revoked', 'Revoked'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    membership = models.OneToOneField(
        HospitalMembership,
        on_delete=models.CASCADE,
        related_name='invitation',
    )
    token_hash = models.CharField(max_length=64)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
        db_index=True,
    )
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='sent_staff_invitations',
    )
    expires_at = models.DateTimeField(db_index=True)
    accepted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f'{self.membership_id} ({self.status})'


class StaffAuditLog(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    hospital = models.ForeignKey(
        Hospital,
        on_delete=models.CASCADE,
        related_name='staff_audit_logs',
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='staff_audit_actions',
    )
    target_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='staff_audit_events',
    )
    action = models.CharField(max_length=100)
    details = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=('hospital', 'created_at'), name='core_staffaudit_hosp_time'),
        ]

    def __str__(self):
        return f'{self.hospital_id} - {self.action}'


class OfflineSyncOperation(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    hospital = models.ForeignKey(
        Hospital,
        on_delete=models.CASCADE,
        related_name='offline_sync_operations',
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='offline_sync_operations',
    )
    operation_id = models.UUIDField()
    operation_type = models.CharField(max_length=32)
    payload_hash = models.CharField(max_length=64)
    result_id = models.CharField(max_length=36)
    response_status = models.PositiveSmallIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=('hospital', 'user', 'operation_id'),
                name='core_unique_offline_sync_operation',
            ),
        ]
        indexes = [
            models.Index(
                fields=('hospital', 'created_at'),
                name='core_offsync_hosp_time',
            ),
        ]


class DatabaseBackupRun(models.Model):
    class Status(models.TextChoices):
        RUNNING = 'running', 'Running'
        SUCCEEDED = 'succeeded', 'Succeeded'
        FAILED = 'failed', 'Failed'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    status = models.CharField(max_length=16, choices=Status.choices, db_index=True)
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    file_name = models.CharField(max_length=255, blank=True)
    bytes_written = models.PositiveBigIntegerField(default=0)
    documents_file_name = models.CharField(max_length=255, blank=True)
    documents_bytes_written = models.PositiveBigIntegerField(default=0)
    error_code = models.CharField(max_length=40, blank=True)

    class Meta:
        indexes = [
            models.Index(
                fields=('status', 'started_at'),
                name='core_dbbackup_status_time',
            ),
        ]


class Patient(models.Model):
    class Gender(models.TextChoices):
        FEMALE = 'female', 'Female'
        MALE = 'male', 'Male'
        OTHER = 'other', 'Other'
        PREFER_NOT_TO_SAY = 'prefer_not_to_say', 'Prefer not to say'

    class BloodGroup(models.TextChoices):
        A_POSITIVE = 'A+', 'A+'
        A_NEGATIVE = 'A-', 'A-'
        B_POSITIVE = 'B+', 'B+'
        B_NEGATIVE = 'B-', 'B-'
        AB_POSITIVE = 'AB+', 'AB+'
        AB_NEGATIVE = 'AB-', 'AB-'
        O_POSITIVE = 'O+', 'O+'
        O_NEGATIVE = 'O-', 'O-'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    hospital = models.ForeignKey(
        Hospital,
        on_delete=models.CASCADE,
        related_name='patients',
    )
    sequence = models.PositiveBigIntegerField()
    patient_number = models.CharField(max_length=48)
    full_name = models.CharField(max_length=200)
    date_of_birth = models.DateField(null=True, blank=True)
    gender = models.CharField(max_length=24, choices=Gender.choices, blank=True)
    mobile = models.CharField(max_length=20)
    alternate_mobile = models.CharField(max_length=20, blank=True)
    email = models.EmailField(max_length=254, blank=True)
    blood_group = models.CharField(max_length=3, choices=BloodGroup.choices, blank=True)
    address = models.TextField(blank=True)
    city = models.CharField(max_length=150, blank=True)
    state = models.CharField(max_length=100, blank=True)
    pincode = models.CharField(max_length=10, blank=True)
    emergency_contact_name = models.CharField(max_length=200, blank=True)
    emergency_contact_number = models.CharField(max_length=20, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='created_patients',
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='updated_patients',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    is_active = models.BooleanField(default=True, db_index=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=('hospital', 'patient_number'),
                name='core_unique_hospital_patient_number',
            ),
            models.UniqueConstraint(
                fields=('hospital', 'sequence'),
                name='core_unique_hospital_patient_sequence',
            ),
        ]
        indexes = [
            models.Index(fields=('hospital', 'created_at'), name='core_patient_hosp_created'),
            models.Index(fields=('hospital', 'mobile'), name='core_patient_hosp_mobile'),
            models.Index(fields=('hospital', 'full_name'), name='core_patient_hosp_name'),
        ]
        ordering = ('-created_at',)

    def __str__(self):
        return f'{self.patient_number} - {self.full_name}'


class Visit(models.Model):
    class Status(models.TextChoices):
        SCHEDULED = 'scheduled', 'Scheduled'
        IN_PROGRESS = 'in_progress', 'In Progress'
        COMPLETED = 'completed', 'Completed'
        CANCELLED = 'cancelled', 'Cancelled'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    hospital = models.ForeignKey(
        Hospital,
        on_delete=models.CASCADE,
        related_name='visits',
    )
    patient = models.ForeignKey(
        Patient,
        on_delete=models.PROTECT,
        related_name='visits',
    )
    sequence = models.PositiveBigIntegerField()
    visit_number = models.CharField(max_length=32)
    assigned_doctor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='assigned_visits',
    )
    visit_datetime = models.DateTimeField(default=timezone.now)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.IN_PROGRESS,
        db_index=True,
    )
    chief_complaint = models.TextField(blank=True)
    symptoms = models.TextField(blank=True)
    diagnosis = models.TextField(blank=True)
    consultation_notes = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='created_visits',
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='updated_visits',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=('hospital', 'visit_number'),
                name='core_unique_hosp_visit_number',
            ),
            models.UniqueConstraint(
                fields=('hospital', 'sequence'),
                name='core_unique_hosp_visit_sequence',
            ),
        ]
        indexes = [
            models.Index(
                fields=('hospital', 'visit_datetime'),
                name='core_visit_hosp_datetime',
            ),
            models.Index(
                fields=('patient', 'visit_datetime'),
                name='core_visit_patient_datetime',
            ),
        ]
        ordering = ('-visit_datetime', '-id')

    def __str__(self):
        return f'{self.visit_number} - {self.patient_id}'


class Prescription(models.Model):
    class Status(models.TextChoices):
        DRAFT = 'draft', 'Draft'
        ISSUED = 'issued', 'Issued'
        CANCELLED = 'cancelled', 'Cancelled'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    hospital = models.ForeignKey(
        Hospital,
        on_delete=models.CASCADE,
        related_name='prescriptions',
    )
    patient = models.ForeignKey(
        Patient,
        on_delete=models.PROTECT,
        related_name='prescriptions',
    )
    visit = models.OneToOneField(
        Visit,
        on_delete=models.PROTECT,
        related_name='prescription',
    )
    prescribing_doctor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='prescriptions_written',
    )
    sequence = models.PositiveBigIntegerField()
    prescription_number = models.CharField(max_length=32)
    prescription_date = models.DateTimeField(default=timezone.now)
    general_instructions = models.TextField(blank=True)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.DRAFT,
        db_index=True,
    )
    cancelled_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='created_prescriptions',
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='updated_prescriptions',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=('hospital', 'prescription_number'),
                name='core_rx_hosp_number',
            ),
            models.UniqueConstraint(
                fields=('hospital', 'sequence'),
                name='core_rx_hosp_sequence',
            ),
        ]
        indexes = [
            models.Index(
                fields=('hospital', 'prescription_date'),
                name='core_rx_hosp_date',
            ),
            models.Index(
                fields=('patient', 'prescription_date'),
                name='core_rx_patient_date',
            ),
        ]
        ordering = ('-prescription_date', '-id')

    def __str__(self):
        return f'{self.prescription_number} - {self.patient_id}'


class PrescriptionItem(models.Model):
    class Route(models.TextChoices):
        ORAL = 'oral', 'Oral'
        TOPICAL = 'topical', 'Topical'
        INHALED = 'inhaled', 'Inhaled'
        INJECTION = 'injection', 'Injection'
        OPHTHALMIC = 'ophthalmic', 'Ophthalmic'
        OTIC = 'otic', 'Otic'
        NASAL = 'nasal', 'Nasal'
        RECTAL = 'rectal', 'Rectal'
        OTHER = 'other', 'Other'

    class Frequency(models.TextChoices):
        MORNING = '1-0-0', '1-0-0'
        AFTERNOON = '0-1-0', '0-1-0'
        NIGHT = '0-0-1', '0-0-1'
        MORNING_NIGHT = '1-0-1', '1-0-1'
        THREE_TIMES = '1-1-1', '1-1-1'
        SOS = 'sos', 'SOS'
        ONCE_DAILY = 'once_daily', 'Once daily'
        TWICE_DAILY = 'twice_daily', 'Twice daily'
        THREE_TIMES_DAILY = 'three_times_daily', 'Three times daily'
        FOUR_TIMES_DAILY = 'four_times_daily', 'Four times daily'
        EVERY_4_HOURS = 'every_4_hours', 'Every 4 hours'
        EVERY_6_HOURS = 'every_6_hours', 'Every 6 hours'
        EVERY_8_HOURS = 'every_8_hours', 'Every 8 hours'
        EVERY_12_HOURS = 'every_12_hours', 'Every 12 hours'
        AS_NEEDED = 'as_needed', 'As needed'
        AS_DIRECTED = 'as_directed', 'As directed'
        OTHER = 'other', 'Other'

    class DurationUnit(models.TextChoices):
        HOURS = 'hours', 'Hours'
        DAYS = 'days', 'Days'
        WEEKS = 'weeks', 'Weeks'
        MONTHS = 'months', 'Months'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    prescription = models.ForeignKey(
        Prescription,
        on_delete=models.CASCADE,
        related_name='medicine_items',
    )
    medicine_name = models.CharField(max_length=200)
    generic_name = models.CharField(max_length=200, blank=True)
    strength = models.CharField(max_length=100, blank=True)
    usage_instructions = models.TextField(blank=True, default='')
    dosage = models.CharField(max_length=100, blank=True, default='')
    route = models.CharField(max_length=20, choices=Route.choices, blank=True, default='')
    route_detail = models.CharField(max_length=100, blank=True)
    frequency = models.CharField(
        max_length=24,
        choices=Frequency.choices,
        blank=True,
        default='',
    )
    frequency_detail = models.CharField(max_length=100, blank=True)
    duration_value = models.PositiveSmallIntegerField(null=True, blank=True)
    duration_unit = models.CharField(
        max_length=10,
        choices=DurationUnit.choices,
        blank=True,
        default='',
    )
    quantity = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal('0.01'))],
        null=True,
        blank=True,
    )
    quantity_unit = models.CharField(max_length=50, blank=True, default='')
    timing_instructions = models.CharField(max_length=200, blank=True)
    additional_instructions = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(
                fields=('prescription', 'created_at'),
                name='core_rxitem_parent_time',
            ),
        ]
        ordering = ('created_at', 'id')

    def __str__(self):
        return self.medicine_name


def patient_document_upload_path(instance, filename):
    extension = Path(filename).suffix.lower()
    return (
        f'patient-documents/{instance.hospital_id}/{instance.patient_id}/'
        f'{uuid.uuid4().hex}{extension}'
    )


class PatientDocument(models.Model):
    class ContentType(models.TextChoices):
        PDF = 'application/pdf', 'PDF'
        JPEG = 'image/jpeg', 'JPEG'
        PNG = 'image/png', 'PNG'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    hospital = models.ForeignKey(
        Hospital,
        on_delete=models.CASCADE,
        related_name='patient_documents',
    )
    patient = models.ForeignKey(
        Patient,
        on_delete=models.CASCADE,
        related_name='documents',
    )
    visit = models.ForeignKey(
        Visit,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='documents',
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='uploaded_patient_documents',
    )
    file = models.FileField(
        storage=private_document_storage,
        upload_to=patient_document_upload_path,
        max_length=255,
    )
    original_filename = models.CharField(max_length=255)
    content_type = models.CharField(max_length=32, choices=ContentType.choices)
    file_size = models.PositiveBigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(
                fields=('hospital', 'patient', 'created_at'),
                name='core_pdoc_hosp_patient_time',
            ),
        ]


class PatientDocumentAccessLog(models.Model):
    class Action(models.TextChoices):
        UPLOADED = 'uploaded', 'Uploaded'
        DOWNLOADED = 'downloaded', 'Downloaded'

    hospital = models.ForeignKey(Hospital, on_delete=models.CASCADE)
    document = models.ForeignKey(
        PatientDocument,
        on_delete=models.PROTECT,
        related_name='access_logs',
    )
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    action = models.CharField(max_length=16, choices=Action.choices)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(
                fields=('hospital', 'created_at'),
                name='core_pdocaudit_hosp_time',
            ),
        ]
