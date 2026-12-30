from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

from django.contrib.auth import get_user_model
from django.db import IntegrityError, close_old_connections, transaction
from django.test import TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase, APIClient

from core.models import (
    AccountProfile,
    Hospital,
    HospitalMembership,
    MembershipRole,
    Patient,
)

User = get_user_model()
PASSWORD = 'PatientSecure!7341'


class HospitalPatientApiTests(APITestCase):
    def setUp(self):
        self.admin = self.create_user('patient.admin', 'admin@example.com', 'Clinic Admin')
        self.hospital = self.create_hospital('Jaid Hospital', self.admin)
        self.membership = self.create_membership(
            self.hospital,
            self.admin,
            [HospitalMembership.Role.HOSPITAL_ADMIN],
        )
        self.client.force_authenticate(self.admin)
        self.client.credentials(HTTP_X_HOSPITAL_ID=str(self.hospital.id))

    def create_user(self, username, email, full_name, active=True):
        user = User.objects.create_user(
            username=username,
            email=email,
            password=PASSWORD,
            is_active=active,
        )
        AccountProfile.objects.create(
            user=user,
            username=username,
            email=email,
            full_name=full_name,
            mobile='+919876543210',
        )
        return user

    def create_hospital(self, name, created_by, hospital_status=Hospital.Status.APPROVED):
        return Hospital.objects.create(
            name=name,
            phone='+912233445566',
            email=f'{name.lower().replace(" ", ".")}@example.com',
            address='12 Main Road',
            village='Nandgaon',
            district='Pune',
            state='Maharashtra',
            pincode='411001',
            status=hospital_status,
            created_by=created_by,
        )

    def create_membership(self, hospital, user, roles, member_status=HospitalMembership.Status.ACTIVE):
        membership = HospitalMembership.objects.create(
            hospital=hospital,
            user=user,
            status=member_status,
            joined_at=timezone.now() if member_status == HospitalMembership.Status.ACTIVE else None,
        )
        MembershipRole.objects.bulk_create([
            MembershipRole(membership=membership, role=role)
            for role in roles
        ])
        return membership

    def patient_values(self, **overrides):
        values = {
            'full_name': 'Anita Sharma',
            'date_of_birth': '1990-04-12',
            'gender': 'female',
            'mobile': '+91 98765 43210',
            'alternate_mobile': '',
            'email': 'anita@example.com',
            'blood_group': 'O+',
            'address': '4 Lake Road',
            'city': 'Pune',
            'state': 'Maharashtra',
            'pincode': '411001',
            'emergency_contact_name': 'Ravi Sharma',
            'emergency_contact_number': '+919876500000',
        }
        values.update(overrides)
        return values

    def register_patient(self, **overrides):
        return self.client.post(
            reverse('patient-list'),
            self.patient_values(**overrides),
            format='json',
        )

    def test_registration_generates_hospital_scoped_numbers_and_returns_basic_details(self):
        first = self.register_patient()
        second = self.register_patient(full_name='Anita Rao')

        self.assertEqual(first.status_code, status.HTTP_201_CREATED)
        self.assertEqual(first.data['patient_number'], f'{self.hospital.hospital_code}-000001')
        self.assertEqual(second.status_code, status.HTTP_201_CREATED)
        self.assertEqual(second.data['patient_number'], f'{self.hospital.hospital_code}-000002')
        self.assertTrue(first.data['is_active'])
        patient = Patient.objects.get(pk=first.data['id'])
        self.assertEqual(patient.created_by, self.admin)
        self.assertEqual(patient.updated_by, self.admin)

        another_hospital = self.create_hospital('City Hospital', self.admin)
        other_membership = self.create_membership(
            another_hospital,
            self.admin,
            [HospitalMembership.Role.HOSPITAL_ADMIN],
        )
        self.client.credentials(HTTP_X_HOSPITAL_ID=str(another_hospital.id))
        third = self.register_patient(full_name='City Patient', mobile='9876543212')

        self.assertEqual(third.status_code, status.HTTP_201_CREATED)
        self.assertEqual(third.data['patient_number'], f'{another_hospital.hospital_code}-000001')
        self.assertNotEqual(other_membership.hospital_id, self.hospital.id)

    def test_registration_ignores_client_supplied_hospital_and_patient_number(self):
        another_hospital = self.create_hospital('City Hospital', self.admin)
        response = self.client.post(
            reverse('patient-list'),
            {
                **self.patient_values(),
                'hospital': str(another_hospital.id),
                'patient_number': 'CLIENT-000001',
                'sequence': 900,
            },
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        patient = Patient.objects.get(pk=response.data['id'])
        self.assertEqual(patient.hospital_id, self.hospital.id)
        self.assertEqual(patient.sequence, 1)
        self.assertEqual(patient.patient_number, f'{self.hospital.hospital_code}-000001')

    def test_database_rejects_duplicate_patient_number_for_same_hospital(self):
        response = self.register_patient()
        patient = Patient.objects.get(pk=response.data['id'])

        with self.assertRaises(IntegrityError), transaction.atomic():
            Patient.objects.create(
                hospital=self.hospital,
                sequence=patient.sequence + 1,
                patient_number=patient.patient_number,
                full_name='Duplicate number',
                mobile='9876543212',
                created_by=self.admin,
                updated_by=self.admin,
            )

    def test_required_fields_mobile_dob_and_choices_are_validated(self):
        missing_name = self.client.post(
            reverse('patient-list'),
            {'mobile': '9876543210'},
            format='json',
        )
        missing_mobile = self.client.post(
            reverse('patient-list'),
            {'full_name': 'Missing Mobile'},
            format='json',
        )
        invalid_mobile = self.register_patient(mobile='phone')
        future_dob = self.register_patient(
            date_of_birth=(timezone.localdate() + timedelta(days=1)).isoformat(),
        )
        invalid_gender = self.register_patient(gender='unknown')

        self.assertEqual(missing_name.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('full_name', missing_name.data)
        self.assertEqual(missing_mobile.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('mobile', missing_mobile.data)
        self.assertEqual(invalid_mobile.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(future_dob.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('date_of_birth', future_dob.data)
        self.assertEqual(invalid_gender.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('gender', invalid_gender.data)

    def test_search_supports_name_mobile_and_patient_number(self):
        created = self.register_patient()
        self.register_patient(full_name='Bhavesh Patel', mobile='9000000000')

        name_result = self.client.get(
            reverse('patient-list'),
            {'search': 'anita', 'search_by': 'name'},
        )
        mobile_result = self.client.get(
            reverse('patient-list'),
            {'search': '98765', 'search_by': 'mobile'},
        )
        number_result = self.client.get(
            reverse('patient-list'),
            {'search': created.data['patient_number'], 'search_by': 'patient_number'},
        )
        empty_result = self.client.get(
            reverse('patient-list'),
            {'search': 'no-match', 'search_by': 'name'},
        )
        invalid_search_by = self.client.get(
            reverse('patient-list'),
            {'search': 'a', 'search_by': 'diagnosis'},
        )

        self.assertEqual(name_result.status_code, status.HTTP_200_OK)
        self.assertEqual(name_result.data['count'], 1)
        self.assertEqual(mobile_result.data['count'], 1)
        self.assertEqual(number_result.data['results'][0]['patient_number'], created.data['patient_number'])
        self.assertEqual(empty_result.data['count'], 0)
        self.assertEqual(empty_result.data['results'], [])
        self.assertEqual(invalid_search_by.status_code, status.HTTP_400_BAD_REQUEST)

    def test_pagination_validates_page_size_and_defaults_to_active_patients(self):
        for index in range(3):
            self.register_patient(
                full_name=f'Patient {index}',
                mobile=f'987654321{index}',
            )
        patient = Patient.objects.order_by('sequence').first()
        self.client.patch(
            reverse('patient-detail', args=(patient.id,)),
            {'is_active': False},
            format='json',
        )

        first_page = self.client.get(reverse('patient-list'), {'page_size': 1})
        second_page = self.client.get(
            reverse('patient-list'),
            {'page': 2, 'page_size': 1},
        )
        inactive_page = self.client.get(
            reverse('patient-list'),
            {'active': 'inactive'},
        )
        invalid_page_size = self.client.get(
            reverse('patient-list'),
            {'page_size': 'many'},
        )
        oversized_page_size = self.client.get(
            reverse('patient-list'),
            {'page_size': 101},
        )

        self.assertEqual(first_page.data['count'], 2)
        self.assertEqual(len(first_page.data['results']), 1)
        self.assertIsNotNone(first_page.data['next'])
        self.assertEqual(second_page.status_code, status.HTTP_200_OK)
        self.assertEqual(len(inactive_page.data['results']), 1)
        self.assertEqual(inactive_page.data['results'][0]['is_active'], False)
        self.assertEqual(invalid_page_size.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(len(oversized_page_size.data['results']), 2)

    def test_receptionist_can_write_doctor_can_read_but_doctor_cannot_write(self):
        receptionist = self.create_user('frontdesk', 'frontdesk@example.com', 'Front Desk')
        self.create_membership(
            self.hospital,
            receptionist,
            [HospitalMembership.Role.RECEPTIONIST],
        )
        doctor = self.create_user('doctor', 'doctor@example.com', 'Clinic Doctor')
        self.create_membership(
            self.hospital,
            doctor,
            [HospitalMembership.Role.DOCTOR],
        )
        self.client.force_authenticate(receptionist)
        created = self.register_patient()
        self.assertEqual(created.status_code, status.HTTP_201_CREATED)
        receptionist_detail = self.client.get(
            reverse('patient-detail', args=(created.data['id'],)),
        )
        self.assertEqual(
            self.client.patch(
                reverse('patient-detail', args=(created.data['id'],)),
                {'full_name': 'Updated Patient'},
                format='json',
            ).status_code,
            status.HTTP_200_OK,
        )
        self.assertEqual(receptionist_detail.status_code, status.HTTP_200_OK)
        deactivated = self.client.patch(
            reverse('patient-detail', args=(created.data['id'],)),
            {'is_active': False},
            format='json',
        )
        reactivated = self.client.patch(
            reverse('patient-detail', args=(created.data['id'],)),
            {'is_active': True},
            format='json',
        )
        self.assertEqual(deactivated.status_code, status.HTTP_200_OK)
        self.assertFalse(deactivated.data['is_active'])
        self.assertEqual(reactivated.status_code, status.HTTP_200_OK)
        self.assertTrue(reactivated.data['is_active'])

        self.client.force_authenticate(doctor)
        list_response = self.client.get(reverse('patient-list'))
        detail_response = self.client.get(reverse('patient-detail', args=(created.data['id'],)))
        create_response = self.register_patient(full_name='Doctor Created', mobile='9876543211')
        update_response = self.client.patch(
            reverse('patient-detail', args=(created.data['id'],)),
            {'full_name': 'Doctor Updated'},
            format='json',
        )
        status_response = self.client.patch(
            reverse('patient-detail', args=(created.data['id'],)),
            {'is_active': False},
            format='json',
        )

        self.assertEqual(list_response.status_code, status.HTTP_200_OK)
        self.assertEqual(detail_response.status_code, status.HTTP_200_OK)
        self.assertEqual(create_response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(update_response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(status_response.status_code, status.HTTP_403_FORBIDDEN)

    def test_patient_detail_requires_authentication_and_returns_404_for_missing_records(self):
        created = self.register_patient()
        detail_url = reverse('patient-detail', args=(created.data['id'],))
        admin_detail = self.client.get(detail_url)
        missing_url = reverse(
            'patient-detail',
            args=('aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',),
        )

        self.client.force_authenticate(user=None)
        unauthenticated = self.client.get(detail_url)
        self.client.force_authenticate(self.admin)
        self.client.credentials(HTTP_X_HOSPITAL_ID=str(self.hospital.id))
        missing_patient = self.client.get(missing_url)
        invalid_patient_id = self.client.get('/api/patients/not-a-uuid/')

        self.assertEqual(admin_detail.status_code, status.HTTP_200_OK)
        self.assertEqual(unauthenticated.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(missing_patient.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(invalid_patient_id.status_code, status.HTTP_404_NOT_FOUND)

    def test_patient_list_and_details_are_scoped_to_selected_hospital(self):
        local_patient = self.register_patient()
        other_hospital = self.create_hospital('City Hospital', self.admin)
        other_user = self.create_user('city.admin', 'city.admin@example.com', 'City Admin')
        self.create_membership(
            other_hospital,
            other_user,
            [HospitalMembership.Role.HOSPITAL_ADMIN],
        )
        other_client = APIClient()
        other_client.force_authenticate(other_user)
        other_client.credentials(HTTP_X_HOSPITAL_ID=str(other_hospital.id))
        other_patient = other_client.post(
            reverse('patient-list'),
            self.patient_values(full_name='City Patient', mobile='9876543212'),
            format='json',
        )

        local_detail = self.client.get(
            reverse('patient-detail', args=(other_patient.data['id'],)),
        )
        local_search = self.client.get(
            reverse('patient-list'),
            {'search': 'City Patient'},
        )

        self.assertEqual(other_patient.status_code, status.HTTP_201_CREATED)
        self.assertEqual(local_detail.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(local_search.data['count'], 0)
        self.assertEqual(local_patient.data['patient_number'], f'{self.hospital.hospital_code}-000001')

    def test_missing_context_suspended_membership_and_hospital_are_denied(self):
        patient = self.register_patient()
        patient_detail_url = reverse('patient-detail', args=(patient.data['id'],))
        self.client.credentials()
        no_context = self.client.get(reverse('patient-list'))
        no_context_detail = self.client.get(patient_detail_url)
        self.assertEqual(no_context.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(no_context_detail.status_code, status.HTTP_403_FORBIDDEN)

        suspended_user = self.create_user('suspended', 'suspended@example.com', 'Suspended')
        self.create_membership(
            self.hospital,
            suspended_user,
            [HospitalMembership.Role.RECEPTIONIST],
            member_status=HospitalMembership.Status.SUSPENDED,
        )
        self.client.force_authenticate(suspended_user)
        self.client.credentials(HTTP_X_HOSPITAL_ID=str(self.hospital.id))
        suspended_membership = self.client.get(reverse('patient-list'))
        suspended_membership_detail = self.client.get(patient_detail_url)
        self.assertEqual(suspended_membership.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(suspended_membership_detail.status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(self.admin)
        self.hospital.status = Hospital.Status.SUSPENDED
        self.hospital.save(update_fields=('status', 'updated_at'))
        suspended_hospital = self.client.get(reverse('patient-list'))
        suspended_hospital_detail = self.client.get(patient_detail_url)
        self.assertEqual(suspended_hospital.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(suspended_hospital_detail.status_code, status.HTTP_403_FORBIDDEN)


class PatientNumberConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.user = User.objects.create_user(
            username='concurrent.admin',
            email='concurrent@example.com',
            password=PASSWORD,
        )
        AccountProfile.objects.create(
            user=self.user,
            username='concurrent.admin',
            email='concurrent@example.com',
            full_name='Concurrent Admin',
            mobile='+919876543210',
        )
        self.hospital = Hospital.objects.create(
            name='Concurrent Hospital',
            phone='+912233445566',
            email='concurrent.hospital@example.com',
            address='12 Main Road',
            village='Nandgaon',
            district='Pune',
            state='Maharashtra',
            pincode='411001',
            status=Hospital.Status.APPROVED,
            created_by=self.user,
        )
        membership = HospitalMembership.objects.create(
            hospital=self.hospital,
            user=self.user,
            status=HospitalMembership.Status.ACTIVE,
        )
        MembershipRole.objects.create(
            membership=membership,
            role=HospitalMembership.Role.HOSPITAL_ADMIN,
        )
        self.user_id = self.user.pk
        self.hospital_id = self.hospital.pk

    @skipUnlessDBFeature('has_select_for_update')
    def test_simultaneous_registrations_receive_distinct_sequential_numbers(self):
        worker_count = 5
        barrier = Barrier(worker_count)

        def register(index):
            close_old_connections()
            try:
                user = User.objects.get(pk=self.user_id)
                client = APIClient()
                client.force_authenticate(user)
                client.credentials(HTTP_X_HOSPITAL_ID=str(self.hospital_id))
                barrier.wait(timeout=10)
                response = client.post(
                    reverse('patient-list'),
                    {
                        'full_name': f'Concurrent Patient {index}',
                        'mobile': f'98765432{index:02d}',
                    },
                    format='json',
                )
                return response.status_code, response.data
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            results = list(executor.map(register, range(worker_count)))

        self.assertEqual([result[0] for result in results], [status.HTTP_201_CREATED] * worker_count)
        numbers = sorted(result[1]['patient_number'] for result in results)
        self.assertEqual(
            numbers,
            [f'{self.hospital.hospital_code}-{sequence:06d}' for sequence in range(1, worker_count + 1)],
        )
