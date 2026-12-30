from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

from django.contrib.auth import get_user_model
from django.db import close_old_connections
from django.test import TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient, APITestCase

from core.models import (
    AccountProfile,
    Hospital,
    HospitalMembership,
    MembershipRole,
    Patient,
    Visit,
)

User = get_user_model()


class HospitalVisitApiTests(APITestCase):
    def setUp(self):
        self.admin = self.create_user('visit.admin', 'visit.admin@example.com', 'Visit Admin')
        self.hospital = self.create_hospital('Jaid Hospital', self.admin)
        self.create_membership(
            self.hospital,
            self.admin,
            [HospitalMembership.Role.HOSPITAL_ADMIN],
        )
        self.receptionist = self.create_user(
            'visit.reception',
            'visit.reception@example.com',
            'Visit Receptionist',
        )
        self.reception_membership = self.create_membership(
            self.hospital,
            self.receptionist,
            [HospitalMembership.Role.RECEPTIONIST],
        )
        self.doctor = self.create_user('visit.doctor', 'visit.doctor@example.com', 'Visit Doctor')
        self.doctor_membership = self.create_membership(
            self.hospital,
            self.doctor,
            [HospitalMembership.Role.DOCTOR],
        )
        self.patient = self.create_patient(self.hospital, self.admin, 'Anita Sharma')
        self.client.force_authenticate(self.receptionist)
        self.select_hospital(self.hospital)

    def create_user(self, username, email, full_name, active=True):
        user = User.objects.create_user(
            username=username,
            email=email,
            password='VisitSecure!7341',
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

    def create_patient(self, hospital, creator, full_name):
        return Patient.objects.create(
            hospital=hospital,
            sequence=1,
            patient_number=f'{hospital.hospital_code}-000001',
            full_name=full_name,
            mobile='9876543210',
            created_by=creator,
            updated_by=creator,
        )

    def select_hospital(self, hospital):
        self.client.credentials(HTTP_X_HOSPITAL_ID=str(hospital.id))

    def create_visit(self, **overrides):
        payload = {
            'patient_id': str(self.patient.id),
            'assigned_doctor_id': str(self.doctor.id),
        }
        payload.update(overrides)
        return self.client.post(reverse('visit-list'), payload, format='json')

    def test_visit_creation_uses_scoped_number_and_in_progress_default(self):
        first = self.create_visit()
        second = self.create_visit()

        self.assertEqual(first.status_code, status.HTTP_201_CREATED, first.data)
        self.assertEqual(first.data['visit_number'], f'{self.hospital.hospital_code}-V000001')
        self.assertEqual(first.data['status'], Visit.Status.IN_PROGRESS)
        self.assertNotIn('diagnosis', first.data)
        self.assertEqual(second.data['visit_number'], f'{self.hospital.hospital_code}-V000002')
        visit = Visit.objects.get(pk=first.data['id'])
        self.assertEqual(visit.created_by, self.receptionist)
        self.assertEqual(visit.updated_by, self.receptionist)

    def test_creation_requires_active_same_hospital_patient_and_doctor(self):
        missing_patient = self.create_visit(patient_id='aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa')
        self.assertEqual(missing_patient.status_code, status.HTTP_404_NOT_FOUND)

        other_hospital = self.create_hospital('City Hospital', self.admin)
        other_doctor = self.create_user('city.doctor', 'city.doctor@example.com', 'City Doctor')
        self.create_membership(
            other_hospital,
            other_doctor,
            [HospitalMembership.Role.DOCTOR],
        )
        foreign_doctor = self.create_visit(assigned_doctor_id=str(other_doctor.id))
        self.assertEqual(foreign_doctor.status_code, status.HTTP_404_NOT_FOUND)

        inactive_patient = self.patient
        inactive_patient.is_active = False
        inactive_patient.save(update_fields=('is_active',))
        inactive_response = self.create_visit()
        self.assertEqual(inactive_response.status_code, status.HTTP_404_NOT_FOUND)

    def test_doctors_can_update_only_assigned_clinical_data(self):
        created = self.create_visit()
        visit_url = reverse('visit-detail', args=(created.data['id'],))
        self.client.force_authenticate(self.doctor)

        detail = self.client.get(visit_url)
        updated = self.client.patch(
            visit_url,
            {'symptoms': 'Fever', 'diagnosis': 'Seasonal flu'},
            format='json',
        )
        completed = self.client.patch(
            visit_url,
            {'status': Visit.Status.COMPLETED},
            format='json',
        )

        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        self.assertIn('diagnosis', detail.data)
        self.assertEqual(updated.status_code, status.HTTP_200_OK)
        self.assertEqual(updated.data['symptoms'], 'Fever')
        self.assertEqual(completed.data['status'], Visit.Status.COMPLETED)

        other_doctor = self.create_user('other.doctor', 'other.doctor@example.com', 'Other Doctor')
        self.create_membership(
            self.hospital,
            other_doctor,
            [HospitalMembership.Role.DOCTOR],
        )
        self.client.force_authenticate(other_doctor)
        other_detail = self.client.get(visit_url)
        denied = self.client.patch(
            visit_url,
            {'diagnosis': 'Unauthorized'},
            format='json',
        )
        denied_cancel = self.client.patch(
            visit_url,
            {'status': Visit.Status.CANCELLED},
            format='json',
        )
        history = self.client.get(reverse('patient-history', args=(self.patient.id,)))
        self.assertEqual(other_detail.status_code, status.HTTP_200_OK)
        self.assertEqual(other_detail.data['diagnosis'], 'Seasonal flu')
        self.assertFalse(other_detail.data['can_edit_clinical'])
        self.assertEqual(history.status_code, status.HTTP_200_OK)
        self.assertEqual(history.data['results'][0]['diagnosis'], 'Seasonal flu')
        self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(denied_cancel.status_code, status.HTTP_403_FORBIDDEN)

    def test_non_doctors_do_not_receive_or_write_clinical_fields(self):
        created = self.create_visit()
        visit = Visit.objects.get(pk=created.data['id'])
        visit.diagnosis = 'Confidential clinical detail'
        visit.save(update_fields=('diagnosis', 'updated_at'))
        self.client.force_authenticate(self.receptionist)

        detail = self.client.get(reverse('visit-detail', args=(visit.id,)))
        attempted_write = self.client.patch(
            reverse('visit-detail', args=(visit.id,)),
            {'diagnosis': 'Attempted change'},
            format='json',
        )
        invalid_create = self.create_visit(diagnosis='Unauthorized input')

        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        self.assertNotIn('diagnosis', detail.data)
        self.assertEqual(attempted_write.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(invalid_create.status_code, status.HTTP_400_BAD_REQUEST)
        visit.refresh_from_db()
        self.assertEqual(visit.diagnosis, 'Confidential clinical detail')

    def test_receptionist_can_complete_visit_without_rx_but_admin_cannot(self):
        created = self.create_visit()
        visit_url = reverse('visit-detail', args=(created.data['id'],))
        completed = self.client.patch(
            visit_url,
            {'status': Visit.Status.COMPLETED},
            format='json',
        )
        self.assertEqual(completed.status_code, status.HTTP_200_OK)
        self.assertEqual(completed.data['status'], Visit.Status.COMPLETED)

        another_visit = self.create_visit()
        self.client.force_authenticate(self.admin)
        denied = self.client.patch(
            reverse('visit-detail', args=(another_visit.data['id'],)),
            {'status': Visit.Status.COMPLETED},
            format='json',
        )
        self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)

    def test_multi_role_user_sees_clinical_data_only_on_assigned_visits(self):
        created = self.create_visit()
        visit = Visit.objects.get(pk=created.data['id'])
        visit.diagnosis = 'Restricted diagnosis'
        visit.save(update_fields=('diagnosis', 'updated_at'))
        MembershipRole.objects.create(
            membership=self.reception_membership,
            role=HospitalMembership.Role.DOCTOR,
        )
        self.client.force_authenticate(self.receptionist)

        list_response = self.client.get(reverse('visit-list'))
        detail_response = self.client.get(reverse('visit-detail', args=(visit.id,)))
        self.assertEqual(list_response.status_code, status.HTTP_200_OK)
        self.assertEqual(detail_response.status_code, status.HTTP_200_OK)
        self.assertTrue(list_response.data['results'][0]['can_view_clinical'])
        self.assertEqual(list_response.data['results'][0]['diagnosis'], 'Restricted diagnosis')
        self.assertFalse(detail_response.data['can_edit_clinical'])
        self.assertEqual(detail_response.data['diagnosis'], 'Restricted diagnosis')
        denied_update = self.client.patch(
            reverse('visit-detail', args=(visit.id,)),
            {'diagnosis': 'Unauthorized update'},
            format='json',
        )
        self.assertEqual(denied_update.status_code, status.HTTP_403_FORBIDDEN)

        visit.assigned_doctor = self.receptionist
        visit.save(update_fields=('assigned_doctor', 'updated_at'))
        assigned_detail = self.client.get(reverse('visit-detail', args=(visit.id,)))
        self.assertTrue(assigned_detail.data['can_edit_clinical'])
        self.assertEqual(assigned_detail.data['diagnosis'], 'Restricted diagnosis')

    def test_history_is_newest_first_paginated_and_tenant_scoped(self):
        oldest = self.create_visit().data
        newest = self.create_visit().data
        Visit.objects.filter(pk=oldest['id']).update(
            visit_datetime=timezone.now() - timedelta(days=1),
        )
        Visit.objects.filter(pk=newest['id']).update(visit_datetime=timezone.now())
        history_url = reverse('patient-history', args=(self.patient.id,))

        response = self.client.get(history_url, {'page_size': 1})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['count'], 2)
        self.assertEqual(response.data['results'][0]['id'], newest['id'])
        self.assertIsNotNone(response.data['next'])

        city_hospital = self.create_hospital('City Hospital', self.admin)
        self.create_membership(
            city_hospital,
            self.receptionist,
            [HospitalMembership.Role.RECEPTIONIST],
        )
        self.select_hospital(city_hospital)
        hidden_history = self.client.get(history_url)
        self.assertEqual(hidden_history.status_code, status.HTTP_404_NOT_FOUND)

    def test_inactive_membership_and_suspended_hospital_are_denied(self):
        self.client.force_authenticate(self.doctor)
        self.doctor_membership.status = HospitalMembership.Status.SUSPENDED
        self.doctor_membership.save(update_fields=('status', 'updated_at'))
        suspended_member = self.client.get(reverse('visit-list'))
        self.assertEqual(suspended_member.status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(self.receptionist)
        self.hospital.status = Hospital.Status.SUSPENDED
        self.hospital.save(update_fields=('status', 'updated_at'))
        suspended_hospital = self.client.get(reverse('visit-list'))
        self.assertEqual(suspended_hospital.status_code, status.HTTP_403_FORBIDDEN)

    def test_terminal_visit_cannot_be_reopened(self):
        created = self.create_visit()
        self.client.force_authenticate(self.doctor)
        visit_url = reverse('visit-detail', args=(created.data['id'],))
        self.client.patch(visit_url, {'status': Visit.Status.COMPLETED}, format='json')

        reopened = self.client.patch(
            visit_url,
            {'status': Visit.Status.IN_PROGRESS},
            format='json',
        )
        self.assertEqual(reopened.status_code, status.HTTP_400_BAD_REQUEST)


class VisitNumberConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.user = User.objects.create_user(
            username='visit.concurrent',
            email='visit.concurrent@example.com',
            password='VisitSecure!7341',
        )
        AccountProfile.objects.create(
            user=self.user,
            username='visit.concurrent',
            email='visit.concurrent@example.com',
            full_name='Concurrent Receptionist',
            mobile='+919876543210',
        )
        self.doctor = User.objects.create_user(
            username='visit.concurrent.doctor',
            email='visit.concurrent.doctor@example.com',
            password='VisitSecure!7341',
        )
        AccountProfile.objects.create(
            user=self.doctor,
            username='visit.concurrent.doctor',
            email='visit.concurrent.doctor@example.com',
            full_name='Concurrent Doctor',
            mobile='+919876543211',
        )
        hospital = Hospital.objects.create(
            name='Concurrent Visit Hospital',
            phone='+912233445566',
            email='visit.concurrent.hospital@example.com',
            address='12 Main Road',
            village='Nandgaon',
            district='Pune',
            state='Maharashtra',
            pincode='411001',
            status=Hospital.Status.APPROVED,
            created_by=self.user,
        )
        reception_membership = HospitalMembership.objects.create(
            hospital=hospital,
            user=self.user,
            status=HospitalMembership.Status.ACTIVE,
        )
        MembershipRole.objects.create(
            membership=reception_membership,
            role=HospitalMembership.Role.RECEPTIONIST,
        )
        doctor_membership = HospitalMembership.objects.create(
            hospital=hospital,
            user=self.doctor,
            status=HospitalMembership.Status.ACTIVE,
        )
        MembershipRole.objects.create(
            membership=doctor_membership,
            role=HospitalMembership.Role.DOCTOR,
        )
        self.patient = Patient.objects.create(
            hospital=hospital,
            sequence=1,
            patient_number=f'{hospital.hospital_code}-000001',
            full_name='Concurrent Patient',
            mobile='9876543210',
            created_by=self.user,
            updated_by=self.user,
        )
        self.hospital_id = hospital.pk
        self.user_id = self.user.pk
        self.doctor_id = self.doctor.pk
        self.patient_id = self.patient.pk

    @skipUnlessDBFeature('has_select_for_update')
    def test_concurrent_visits_receive_distinct_sequential_numbers(self):
        worker_count = 4
        barrier = Barrier(worker_count)

        def create_visit(index):
            close_old_connections()
            try:
                user = User.objects.get(pk=self.user_id)
                client = APIClient()
                client.force_authenticate(user)
                client.credentials(HTTP_X_HOSPITAL_ID=str(self.hospital_id))
                barrier.wait(timeout=10)
                response = client.post(
                    reverse('visit-list'),
                    {
                        'patient_id': str(self.patient_id),
                        'assigned_doctor_id': self.doctor_id,
                    },
                    format='json',
                )
                return response.status_code, response.data
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            results = list(executor.map(create_visit, range(worker_count)))

        self.assertEqual(
            [result[0] for result in results],
            [status.HTTP_201_CREATED] * worker_count,
        )
        visit_numbers = sorted(result[1]['visit_number'] for result in results)
        hospital = Hospital.objects.get(pk=self.hospital_id)
        self.assertEqual(
            visit_numbers,
            [f'{hospital.hospital_code}-V{number:06d}' for number in range(1, worker_count + 1)],
        )
