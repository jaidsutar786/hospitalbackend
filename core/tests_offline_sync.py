import uuid

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from core.models import (
    AccountProfile,
    Hospital,
    HospitalMembership,
    MembershipRole,
    OfflineSyncOperation,
    Patient,
    Prescription,
    Visit,
)

User = get_user_model()


class OfflineSyncApiTests(TestCase):
    def setUp(self):
        self.admin = self.create_user('offline.admin', 'offline.admin@example.com')
        self.hospital = Hospital.objects.create(
            name='Offline Hospital',
            phone='+912233445566',
            email='offline.hospital@example.com',
            address='12 Main Road',
            village='Nandgaon',
            district='Pune',
            state='Maharashtra',
            pincode='411001',
            status=Hospital.Status.APPROVED,
            created_by=self.admin,
        )
        self.membership = HospitalMembership.objects.create(
            hospital=self.hospital,
            user=self.admin,
            status=HospitalMembership.Status.ACTIVE,
            joined_at=timezone.now(),
        )
        MembershipRole.objects.create(
            membership=self.membership,
            role=HospitalMembership.Role.HOSPITAL_ADMIN,
        )
        self.doctor = self.create_user('offline.doctor', 'offline.doctor@example.com')
        self.doctor_membership = HospitalMembership.objects.create(
            hospital=self.hospital,
            user=self.doctor,
            status=HospitalMembership.Status.ACTIVE,
            joined_at=timezone.now(),
        )
        MembershipRole.objects.create(
            membership=self.doctor_membership,
            role=HospitalMembership.Role.DOCTOR,
        )
        self.client = APIClient()
        self.client.force_authenticate(self.admin)
        self.client.credentials(HTTP_X_HOSPITAL_ID=str(self.hospital.id))

    def create_user(self, username, email):
        user = User.objects.create_user(username=username, email=email, password='OfflineSecure!7341')
        AccountProfile.objects.create(
            user=user,
            username=username,
            email=email,
            full_name=username,
            mobile='+919876543210',
        )
        return user

    def post_operation(self, operation_id, operation_type, data):
        return self.client.post(
            reverse('offline-sync'),
            {
                'operation_id': str(operation_id),
                'operation_type': operation_type,
                'data': data,
            },
            format='json',
        )

    def test_patient_registration_is_idempotent_and_key_cannot_be_reused(self):
        operation_id = uuid.uuid4()
        data = {
            'full_name': 'Anita Sharma',
            'mobile': '9876543210',
            'date_of_birth': None,
        }

        first = self.post_operation(operation_id, 'create_patient', data)
        retry = self.post_operation(operation_id, 'create_patient', data)
        different_payload = self.post_operation(
            operation_id,
            'create_patient',
            {**data, 'full_name': 'Different Patient'},
        )

        self.assertEqual(first.status_code, status.HTTP_201_CREATED, first.data)
        self.assertEqual(retry.status_code, status.HTTP_201_CREATED, retry.data)
        self.assertEqual(first.data['record']['id'], retry.data['record']['id'])
        self.assertEqual(Patient.objects.filter(hospital=self.hospital).count(), 1)
        self.assertEqual(OfflineSyncOperation.objects.count(), 1)
        self.assertEqual(different_payload.status_code, status.HTTP_400_BAD_REQUEST)

    def test_stale_patient_update_returns_server_version_without_overwriting(self):
        patient = Patient.objects.create(
            hospital=self.hospital,
            sequence=1,
            patient_number=f'{self.hospital.hospital_code}-000001',
            full_name='Original Name',
            mobile='9876543210',
            created_by=self.admin,
            updated_by=self.admin,
        )
        base_version = patient.updated_at.isoformat()
        patient.full_name = 'Changed on another device'
        patient.updated_at = timezone.now()
        patient.save(update_fields=('full_name', 'updated_at'))

        response = self.post_operation(
            uuid.uuid4(),
            'update_patient',
            {
                'record_id': str(patient.id),
                'base_updated_at': base_version,
                'full_name': 'Offline edit',
            },
        )

        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(response.data['code'], 'conflict')
        self.assertEqual(response.data['server_record']['full_name'], 'Changed on another device')
        patient.refresh_from_db()
        self.assertEqual(patient.full_name, 'Changed on another device')

    def test_visit_creation_is_idempotent_and_doctors_cannot_register_patients(self):
        patient = Patient.objects.create(
            hospital=self.hospital,
            sequence=1,
            patient_number=f'{self.hospital.hospital_code}-000001',
            full_name='Anita Sharma',
            mobile='9876543210',
            created_by=self.admin,
            updated_by=self.admin,
        )
        operation_id = uuid.uuid4()
        data = {
            'patient_id': str(patient.id),
            'assigned_doctor_id': self.doctor.id,
        }
        first = self.post_operation(operation_id, 'create_visit', data)
        retry = self.post_operation(operation_id, 'create_visit', data)
        self.assertEqual(first.status_code, status.HTTP_201_CREATED, first.data)
        self.assertEqual(retry.status_code, status.HTTP_201_CREATED, retry.data)
        self.assertEqual(first.data['record']['id'], retry.data['record']['id'])
        self.assertEqual(Visit.objects.filter(hospital=self.hospital).count(), 1)

        self.client.force_authenticate(self.doctor)
        denied = self.post_operation(
            uuid.uuid4(),
            'create_patient',
            {'full_name': 'Denied', 'mobile': '9876543210'},
        )
        self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)

    def test_prescription_creation_uses_existing_doctor_permissions_and_is_idempotent(self):
        patient = Patient.objects.create(
            hospital=self.hospital,
            sequence=1,
            patient_number=f'{self.hospital.hospital_code}-000001',
            full_name='Anita Sharma',
            mobile='9876543210',
            created_by=self.admin,
            updated_by=self.admin,
        )
        visit = Visit.objects.create(
            hospital=self.hospital,
            patient=patient,
            sequence=1,
            visit_number=f'{self.hospital.hospital_code}-V000001',
            assigned_doctor=self.doctor,
            created_by=self.admin,
            updated_by=self.admin,
        )
        self.client.force_authenticate(self.doctor)
        operation_id = uuid.uuid4()
        data = {
            'visit_id': str(visit.id),
            'medicine_items': [
                {
                    'medicine_name': 'Paracetamol',
                    'usage_instructions': 'One tablet after meals.',
                },
            ],
        }

        first = self.post_operation(operation_id, 'create_prescription', data)
        retry = self.post_operation(operation_id, 'create_prescription', data)

        self.assertEqual(first.status_code, status.HTTP_201_CREATED, first.data)
        self.assertEqual(retry.status_code, status.HTTP_201_CREATED, retry.data)
        self.assertEqual(first.data['record']['id'], retry.data['record']['id'])
        self.assertEqual(Prescription.objects.filter(visit=visit).count(), 1)
