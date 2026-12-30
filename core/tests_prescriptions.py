from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from tempfile import TemporaryDirectory
from threading import Barrier

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import close_old_connections
from django.test import TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from rest_framework import status
from rest_framework.test import APIClient, APITestCase

from core.models import (
    AccountProfile,
    Hospital,
    HospitalMembership,
    MembershipRole,
    Patient,
    Prescription,
    PrescriptionItem,
    Visit,
)

User = get_user_model()
PASSWORD = 'PrescriptionSecure!7341'


class HospitalPrescriptionApiTests(APITestCase):
    def setUp(self):
        self.admin = self.create_user('rx.admin', 'rx.admin@example.com', 'RX Admin')
        self.hospital = self.create_hospital('Jaid Hospital', self.admin)
        self.create_membership(
            self.hospital,
            self.admin,
            [HospitalMembership.Role.HOSPITAL_ADMIN],
        )
        self.doctor = self.create_user('rx.doctor', 'rx.doctor@example.com', 'Dr Asha Rao')
        self.doctor_membership = self.create_membership(
            self.hospital,
            self.doctor,
            [HospitalMembership.Role.DOCTOR],
        )
        self.receptionist = self.create_user(
            'rx.reception',
            'rx.reception@example.com',
            'RX Receptionist',
        )
        self.create_membership(
            self.hospital,
            self.receptionist,
            [HospitalMembership.Role.RECEPTIONIST],
        )
        self.patient = self.create_patient(self.hospital, self.admin, 'Anita Sharma', 1)
        self.visit = self.create_visit(self.hospital, self.patient, self.doctor, 1)
        self.client.force_authenticate(self.doctor)
        self.select_hospital(self.hospital)

    def create_user(self, username, email, full_name, superuser=False):
        user = User.objects.create_user(
            username=username,
            email=email,
            password=PASSWORD,
            is_superuser=superuser,
            is_staff=superuser,
        )
        if not superuser:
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

    def create_patient(self, hospital, creator, full_name, sequence):
        return Patient.objects.create(
            hospital=hospital,
            sequence=sequence,
            patient_number=f'{hospital.hospital_code}-{sequence:06d}',
            full_name=full_name,
            mobile=f'98765432{sequence:02d}',
            created_by=creator,
            updated_by=creator,
        )

    def create_visit(self, hospital, patient, doctor, sequence, visit_status=Visit.Status.IN_PROGRESS):
        return Visit.objects.create(
            hospital=hospital,
            patient=patient,
            sequence=sequence,
            visit_number=f'{hospital.hospital_code}-V{sequence:06d}',
            assigned_doctor=doctor,
            visit_datetime=timezone.now(),
            status=visit_status,
            created_by=self.admin,
            updated_by=self.admin,
        )

    def select_hospital(self, hospital):
        self.client.credentials(HTTP_X_HOSPITAL_ID=str(hospital.id))

    def item_data(self, **overrides):
        item = {
            'medicine_name': 'Test medicine',
            'generic_name': 'Example generic',
            'strength': '10 mg',
            'dosage': '1 unit',
            'route': PrescriptionItem.Route.ORAL,
            'frequency': PrescriptionItem.Frequency.TWICE_DAILY,
            'duration_value': 3,
            'duration_unit': PrescriptionItem.DurationUnit.DAYS,
            'quantity': '6',
            'quantity_unit': 'units',
            'timing_instructions': 'Timing as specified by prescriber',
            'additional_instructions': '',
        }
        item.update(overrides)
        return item

    def create_payload(self, visit=None, **overrides):
        payload = {
            'visit_id': str((visit or self.visit).id),
            'general_instructions': 'Follow the instructions provided by your Doctor.',
            'medicine_items': [
                self.item_data(),
                self.item_data(medicine_name='Second test medicine'),
            ],
        }
        payload.update(overrides)
        return payload

    def create_prescription(self, visit=None, **overrides):
        return self.client.post(
            reverse('prescription-list'),
            self.create_payload(visit, **overrides),
            format='json',
        )

    def test_assigned_doctor_creates_server_numbered_prescription_with_multiple_items(self):
        self.patient.date_of_birth = timezone.localdate().replace(year=timezone.localdate().year - 34)
        self.patient.gender = Patient.Gender.FEMALE
        self.patient.save(update_fields=('date_of_birth', 'gender'))
        response = self.create_prescription()

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data['prescription_number'], 'RX-000001')
        self.assertEqual(response.data['status'], Prescription.Status.ISSUED)
        self.assertEqual(len(response.data['medicine_items']), 2)
        self.assertEqual(response.data['hospital_name'], self.hospital.name)
        self.assertIn(self.hospital.address, response.data['hospital_address'])
        self.assertEqual(response.data['hospital_phone'], self.hospital.phone)
        self.assertEqual(response.data['hospital_email'], self.hospital.email)
        self.assertIsNone(response.data['hospital_logo_url'])
        self.assertEqual(response.data['patient_gender'], Patient.Gender.FEMALE)
        self.assertEqual(response.data['patient_date_of_birth'], self.patient.date_of_birth.isoformat())
        self.assertEqual(response.data['visit_number'], self.visit.visit_number)
        prescription = Prescription.objects.get(pk=response.data['id'])
        self.assertEqual(prescription.hospital, self.hospital)
        self.assertEqual(prescription.patient, self.patient)
        self.assertEqual(prescription.visit, self.visit)
        self.assertEqual(prescription.prescribing_doctor, self.doctor)

    def test_prescription_detail_includes_its_hospital_logo(self):
        with TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                image_content = BytesIO()
                Image.new('RGB', (2, 2), 'white').save(image_content, format='PNG')
                self.hospital.logo.save(
                    'hospital-logo.png',
                    SimpleUploadedFile(
                        'hospital-logo.png',
                        image_content.getvalue(),
                        content_type='image/png',
                    ),
                    save=True,
                )
                response = self.create_prescription()

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertIn(
            f'/media/hospital-logos/{self.hospital.id}/',
            response.data['hospital_logo_url'],
        )

    def test_client_cannot_supply_derived_relationships_or_number(self):
        response = self.client.post(
            reverse('prescription-list'),
            self.create_payload(
                hospital_id=str(self.hospital.id),
                patient_id=str(self.patient.id),
                prescribing_doctor_id=self.doctor.id,
                prescription_number='CLIENT-RX-1',
            ),
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(Prescription.objects.exists())

    def test_duplicate_visit_prescription_is_rejected_without_overwriting(self):
        first = self.create_prescription()
        second = self.create_prescription()

        self.assertEqual(first.status_code, status.HTTP_201_CREATED)
        self.assertEqual(second.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(Prescription.objects.count(), 1)
        self.assertEqual(Prescription.objects.get().prescription_number, 'RX-000001')

    def test_numbers_are_sequential_per_hospital(self):
        self.create_prescription()
        second_patient = self.create_patient(self.hospital, self.admin, 'Bhavesh Patel', 2)
        second_visit = self.create_visit(self.hospital, second_patient, self.doctor, 2)
        second = self.create_prescription(second_visit)

        city_hospital = self.create_hospital('City Hospital', self.admin)
        city_doctor = self.create_user('city.rx.doctor', 'city.rx@example.com', 'City Doctor')
        self.create_membership(city_hospital, city_doctor, [HospitalMembership.Role.DOCTOR])
        city_patient = self.create_patient(city_hospital, self.admin, 'City Patient', 1)
        city_visit = self.create_visit(city_hospital, city_patient, city_doctor, 1)
        self.client.force_authenticate(city_doctor)
        self.select_hospital(city_hospital)
        city = self.create_prescription(city_visit)

        self.assertEqual(second.data['prescription_number'], 'RX-000002')
        self.assertEqual(city.status_code, status.HTTP_201_CREATED)
        self.assertEqual(city.data['prescription_number'], 'RX-000001')

    def test_creation_requires_assigned_doctor_and_in_progress_visit(self):
        another_doctor = self.create_user(
            'another.rx.doctor',
            'another.rx@example.com',
            'Another Doctor',
        )
        self.create_membership(
            self.hospital,
            another_doctor,
            [HospitalMembership.Role.DOCTOR],
        )
        other_visit = self.create_visit(
            self.hospital,
            self.patient,
            another_doctor,
            2,
        )
        denied = self.create_prescription(other_visit)
        self.assertEqual(denied.status_code, status.HTTP_404_NOT_FOUND)

        self.visit.status = Visit.Status.COMPLETED
        self.visit.save(update_fields=('status',))
        closed_visit = self.create_prescription(self.visit)
        self.assertEqual(closed_visit.status_code, status.HTTP_400_BAD_REQUEST)

    def test_invalid_or_empty_medicine_data_is_rejected(self):
        empty = self.create_prescription(medicine_items=[])
        missing_instructions = self.create_prescription(
            medicine_items=[{'medicine_name': 'Name only medicine'}],
        )
        invalid_route = self.create_prescription(
            medicine_items=[self.item_data(route='invalid')],
        )
        invalid_frequency = self.create_prescription(
            medicine_items=[self.item_data(frequency='invalid')],
        )
        invalid_quantity = self.create_prescription(
            medicine_items=[self.item_data(quantity='0')],
        )
        invalid_duration = self.create_prescription(
            medicine_items=[self.item_data(duration_value=0)],
        )
        partial_duration = self.create_prescription(
            medicine_items=[{
                'medicine_name': 'Partial duration medicine',
                'usage_instructions': 'As directed',
                'duration_value': 3,
            }],
        )
        missing_other_route = self.create_prescription(
            medicine_items=[self.item_data(route=PrescriptionItem.Route.OTHER)],
        )
        blank_name = self.create_prescription(
            medicine_items=[self.item_data(medicine_name='   ')],
        )

        for response in (
            empty,
            missing_instructions,
            invalid_route,
            invalid_frequency,
            invalid_quantity,
            invalid_duration,
            partial_duration,
            missing_other_route,
            blank_name,
        ):
            self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(Prescription.objects.exists())

    def test_receptionist_can_manage_hospital_prescriptions_but_admin_cannot(self):
        prescription = self.create_prescription()
        detail_url = reverse('prescription-detail', args=(prescription.data['id'],))
        second_patient = self.create_patient(self.hospital, self.admin, 'Bhavesh Patel', 2)
        second_visit = self.create_visit(self.hospital, second_patient, self.doctor, 2)

        self.client.force_authenticate(self.receptionist)
        allowed_list = self.client.get(reverse('prescription-list'))
        allowed_detail = self.client.get(detail_url)
        allowed_create = self.create_prescription(second_visit)
        self.assertEqual(allowed_list.status_code, status.HTTP_200_OK)
        self.assertEqual(allowed_detail.status_code, status.HTTP_200_OK)
        self.assertEqual(allowed_create.status_code, status.HTTP_201_CREATED)
        self.assertEqual(allowed_create.data['prescribing_doctor'], self.doctor.id)
        self.assertEqual(
            Prescription.objects.get(pk=allowed_create.data['id']).created_by,
            self.receptionist,
        )
        denied_cancel = self.client.patch(
            reverse('prescription-detail', args=(allowed_create.data['id'],)),
            {'status': Prescription.Status.CANCELLED},
            format='json',
        )
        self.assertEqual(denied_cancel.status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(self.admin)
        denied_list = self.client.get(reverse('prescription-list'))
        denied_detail = self.client.get(detail_url)
        denied_create = self.create_prescription()
        self.assertEqual(denied_list.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(denied_detail.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(denied_create.status_code, status.HTTP_403_FORBIDDEN)

        platform_admin = self.create_user(
            'platform.rx.admin',
            'platform.rx.admin@example.com',
            'Platform Admin',
            superuser=True,
        )
        self.client.force_authenticate(platform_admin)
        self.select_hospital(self.hospital)
        platform_response = self.client.get(detail_url)
        self.assertEqual(platform_response.status_code, status.HTTP_403_FORBIDDEN)

    def test_receptionist_saves_prescription_and_completes_visit_in_one_transaction(self):
        self.client.force_authenticate(self.receptionist)
        response = self.client.post(
            reverse('prescription-list'),
            {
                'visit_id': str(self.visit.id),
                'complete_visit': True,
                'medicine_items': [self.item_data()],
            },
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.status, Visit.Status.COMPLETED)
        self.assertEqual(response.data['prescribing_doctor'], self.doctor.id)
        self.assertFalse(response.data['can_edit'])
        rejected_edit = self.client.patch(
            reverse('prescription-detail', args=(response.data['id'],)),
            {'general_instructions': 'Late receptionist edit'},
            format='json',
        )
        self.assertEqual(rejected_edit.status_code, status.HTTP_403_FORBIDDEN)

    def test_assigned_doctor_can_save_clinical_details_and_complete_with_prescription(self):
        response = self.client.post(
            reverse('prescription-list'),
            {
                'visit_id': str(self.visit.id),
                'complete_visit': True,
                'clinical_details': {
                    'chief_complaint': 'Headache',
                    'diagnosis': 'Doctor-entered diagnosis',
                },
                'medicine_items': [self.item_data()],
            },
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.status, Visit.Status.COMPLETED)
        self.assertEqual(self.visit.chief_complaint, 'Headache')
        self.assertEqual(self.visit.diagnosis, 'Doctor-entered diagnosis')

    def test_receptionist_cannot_save_doctor_clinical_details(self):
        self.client.force_authenticate(self.receptionist)
        response = self.client.post(
            reverse('prescription-list'),
            {
                'visit_id': str(self.visit.id),
                'complete_visit': True,
                'clinical_details': {'diagnosis': 'Restricted'},
                'medicine_items': [self.item_data()],
            },
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(Prescription.objects.exists())
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.status, Visit.Status.IN_PROGRESS)

    def test_cross_hospital_prescription_access_is_not_found(self):
        prescription = self.create_prescription()
        city_hospital = self.create_hospital('City Hospital', self.admin)
        city_doctor = self.create_user('city.doctor', 'city.doctor@example.com', 'City Doctor')
        self.create_membership(city_hospital, city_doctor, [HospitalMembership.Role.DOCTOR])
        self.client.force_authenticate(city_doctor)
        self.select_hospital(city_hospital)

        response = self.client.get(reverse('prescription-detail', args=(prescription.data['id'],)))
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

        self.create_membership(
            city_hospital,
            self.receptionist,
            [HospitalMembership.Role.RECEPTIONIST],
        )
        self.client.force_authenticate(self.receptionist)
        foreign_reception_response = self.client.get(
            reverse('prescription-detail', args=(prescription.data['id'],)),
        )
        self.assertEqual(foreign_reception_response.status_code, status.HTTP_404_NOT_FOUND)

    def test_saved_prescription_can_be_updated_and_items_remain_scoped(self):
        created = self.create_prescription()
        detail_url = reverse('prescription-detail', args=(created.data['id'],))
        items = created.data['medicine_items']
        edited_item = {
            **self.item_data(medicine_name='Updated test medicine'),
            'id': items[0]['id'],
        }
        updated = self.client.patch(
            detail_url,
            {
                'medicine_items': [
                    edited_item,
                    self.item_data(medicine_name='Added test medicine'),
                ],
                'remove_item_ids': [items[1]['id']],
            },
            format='json',
        )
        self.assertEqual(updated.status_code, status.HTTP_200_OK)
        self.assertEqual(len(updated.data['medicine_items']), 2)
        self.assertEqual(
            {item['medicine_name'] for item in updated.data['medicine_items']},
            {'Updated test medicine', 'Added test medicine'},
        )

        second_patient = self.create_patient(self.hospital, self.admin, 'Second Patient', 2)
        second_visit = self.create_visit(self.hospital, second_patient, self.doctor, 2)
        second_rx = self.create_prescription(second_visit)
        foreign_item_id = second_rx.data['medicine_items'][0]['id']
        foreign_update = self.client.patch(
            detail_url,
            {
                'medicine_items': [{
                    **self.item_data(),
                    'id': foreign_item_id,
                }],
            },
            format='json',
        )
        partial_item_update = self.client.patch(
            detail_url,
            {'medicine_items': [{'id': items[0]['id'], 'medicine_name': 'Partial update'}]},
            format='json',
        )
        parent_spoof = self.client.patch(
            detail_url,
            {'visit_id': str(second_visit.id)},
            format='json',
        )
        self.assertEqual(foreign_update.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(partial_item_update.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(parent_spoof.status_code, status.HTTP_400_BAD_REQUEST)

        updated_after_save = self.client.patch(
            detail_url,
            {'medicine_items': [{
                **self.item_data(medicine_name='Changed after save'),
                'id': updated.data['medicine_items'][0]['id'],
            }]},
            format='json',
        )
        self.assertEqual(updated_after_save.status_code, status.HTTP_200_OK)
        self.assertIn(
            'Changed after save',
            {item['medicine_name'] for item in updated_after_save.data['medicine_items']},
        )

    def test_last_item_cannot_be_removed_and_cancel_is_soft_and_final(self):
        created = self.create_prescription()
        detail_url = reverse('prescription-detail', args=(created.data['id'],))
        remove_all = self.client.patch(
            detail_url,
            {'remove_item_ids': [item['id'] for item in created.data['medicine_items']]},
            format='json',
        )
        self.assertEqual(remove_all.status_code, status.HTTP_400_BAD_REQUEST)

        cancelled = self.client.patch(
            detail_url,
            {'status': Prescription.Status.CANCELLED},
            format='json',
        )
        prescription = Prescription.objects.get(pk=created.data['id'])
        self.assertEqual(cancelled.data['status'], Prescription.Status.CANCELLED)
        self.assertIsNotNone(prescription.cancelled_at)
        self.assertEqual(Prescription.objects.count(), 1)

        cannot_reopen = self.client.patch(
            detail_url,
            {'status': Prescription.Status.DRAFT},
            format='json',
        )
        self.assertEqual(cannot_reopen.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(self.create_prescription().status_code, status.HTTP_409_CONFLICT)

    def test_saved_prescription_does_not_block_visit_completion_but_blocks_reassignment(self):
        created = self.create_prescription()
        visit_url = reverse('visit-detail', args=(self.visit.id,))
        reassignment_target = self.create_user(
            'reassign.rx.doctor',
            'reassign.rx@example.com',
            'Reassignment Doctor',
        )
        self.create_membership(
            self.hospital,
            reassignment_target,
            [HospitalMembership.Role.DOCTOR],
        )
        self.client.force_authenticate(self.admin)
        reassign = self.client.patch(
            visit_url,
            {'assigned_doctor_id': reassignment_target.id},
            format='json',
        )
        self.assertEqual(reassign.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(created.data['status'], Prescription.Status.ISSUED)

        self.client.force_authenticate(self.doctor)
        complete_issued = self.client.patch(
            visit_url,
            {'status': Visit.Status.COMPLETED},
            format='json',
        )
        self.assertEqual(complete_issued.status_code, status.HTTP_200_OK)
        updated_after_completion = self.client.patch(
            reverse('prescription-detail', args=(created.data['id'],)),
            {
                'general_instructions': 'Updated after visit completion.',
            },
            format='json',
        )
        self.assertEqual(updated_after_completion.status_code, status.HTTP_200_OK)

    def test_compact_item_fields_do_not_require_route_or_quantity(self):
        response = self.create_prescription(
            medicine_items=[{
                'medicine_name': 'Compact-entry medicine',
                'dosage': '1 Tablet',
                'frequency': '1-0-1',
                'duration_value': 3,
                'duration_unit': PrescriptionItem.DurationUnit.DAYS,
                'timing_instructions': 'After Food',
            }],
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data['medicine_items'][0]['frequency'], '1-0-1')
        self.assertIsNone(response.data['medicine_items'][0]['quantity'])
        self.assertEqual(response.data['medicine_items'][0]['route'], '')

    def test_simple_medicine_name_and_how_to_instructions_need_no_structured_fields(self):
        response = self.create_prescription(
            medicine_items=[{
                'medicine_name': 'Simple-entry medicine',
                'usage_instructions': 'As directed by the Doctor',
            }],
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        medicine = response.data['medicine_items'][0]
        self.assertEqual(medicine['usage_instructions'], 'As directed by the Doctor')
        self.assertEqual(medicine['dosage'], '')
        self.assertEqual(medicine['frequency'], '')
        self.assertIsNone(medicine['duration_value'])

    def test_custom_medicine_values_and_food_instruction_are_saved(self):
        response = self.create_prescription(
            medicine_items=[{
                'medicine_name': 'Manually entered medicine',
                'dosage': 'Custom dosage',
                'frequency': PrescriptionItem.Frequency.OTHER,
                'frequency_detail': 'Custom schedule entered by Doctor',
                'duration_value': 20,
                'duration_unit': PrescriptionItem.DurationUnit.DAYS,
                'timing_instructions': 'Before Food',
            }],
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        medicine = response.data['medicine_items'][0]
        self.assertEqual(medicine['medicine_name'], 'Manually entered medicine')
        self.assertEqual(medicine['dosage'], 'Custom dosage')
        self.assertEqual(medicine['frequency_detail'], 'Custom schedule entered by Doctor')
        self.assertEqual(medicine['duration_value'], 20)
        self.assertEqual(medicine['timing_instructions'], 'Before Food')

    def test_medicine_suggestions_use_only_the_doctors_selected_hospital_history(self):
        own_prescription = self.create_prescription()
        another_doctor = self.create_user(
            'private.rx.doctor',
            'private.rx@example.com',
            'Private Doctor',
        )
        self.create_membership(
            self.hospital,
            another_doctor,
            [HospitalMembership.Role.DOCTOR],
        )
        another_patient = self.create_patient(self.hospital, self.admin, 'Private Patient', 2)
        another_visit = self.create_visit(
            self.hospital,
            another_patient,
            another_doctor,
            2,
        )
        private_prescription = Prescription.objects.create(
            hospital=self.hospital,
            patient=another_patient,
            visit=another_visit,
            prescribing_doctor=another_doctor,
            sequence=2,
            prescription_number='RX-000002',
            status=Prescription.Status.ISSUED,
            created_by=another_doctor,
            updated_by=another_doctor,
        )
        PrescriptionItem.objects.create(
            prescription=private_prescription,
            medicine_name='Private medicine',
            dosage='1 Tablet',
            frequency='1-0-0',
            duration_value=1,
            duration_unit=PrescriptionItem.DurationUnit.DAYS,
        )

        suggestions = self.client.get(
            reverse('prescription-medicine-search'),
            {'search': 'Test'},
        )
        private_suggestion = self.client.get(
            reverse('prescription-medicine-search'),
            {'search': 'Private'},
        )
        short_search = self.client.get(
            reverse('prescription-medicine-search'),
            {'search': 'T'},
        )
        self.assertEqual(suggestions.status_code, status.HTTP_200_OK)
        self.assertEqual(len(suggestions.data), 2)
        self.assertEqual(private_suggestion.data, [])
        self.assertEqual(short_search.data, [])
        self.client.patch(
            reverse('prescription-detail', args=(own_prescription.data['id'],)),
            {'status': Prescription.Status.CANCELLED},
            format='json',
        )
        cancelled_suggestions = self.client.get(
            reverse('prescription-medicine-search'),
            {'search': 'Test'},
        )
        self.assertEqual(cancelled_suggestions.data, [])

    def test_visit_cannot_be_cancelled_until_prescription_is_cancelled(self):
        created = self.create_prescription()
        prescription_url = reverse('prescription-detail', args=(created.data['id'],))
        visit_url = reverse('visit-detail', args=(self.visit.id,))
        self.client.patch(
            prescription_url,
            {'status': Prescription.Status.ISSUED},
            format='json',
        )

        self.client.force_authenticate(self.admin)
        blocked_cancel = self.client.patch(
            visit_url,
            {'status': Visit.Status.CANCELLED},
            format='json',
        )
        self.assertEqual(blocked_cancel.status_code, status.HTTP_400_BAD_REQUEST)

        self.client.force_authenticate(self.doctor)
        prescription_cancel = self.client.patch(
            prescription_url,
            {'status': Prescription.Status.CANCELLED},
            format='json',
        )
        self.client.force_authenticate(self.admin)
        allowed_cancel = self.client.patch(
            visit_url,
            {'status': Visit.Status.CANCELLED},
            format='json',
        )
        self.assertEqual(prescription_cancel.data['status'], Prescription.Status.CANCELLED)
        self.assertEqual(allowed_cancel.status_code, status.HTTP_200_OK)

    def test_list_filters_and_pagination_are_scoped(self):
        first = self.create_prescription()
        patient_two = self.create_patient(self.hospital, self.admin, 'Patient Two', 2)
        visit_two = self.create_visit(self.hospital, patient_two, self.doctor, 2)
        second = self.create_prescription(visit_two)

        first_page = self.client.get(reverse('prescription-list'), {'page_size': 1})
        patient_filter = self.client.get(
            reverse('prescription-list'),
            {'patient_id': str(patient_two.id)},
        )
        visit_filter = self.client.get(
            reverse('prescription-list'),
            {'visit_id': str(visit_two.id)},
        )
        number_filter = self.client.get(
            reverse('prescription-list'),
            {'prescription_number': second.data['prescription_number']},
        )
        date_filter = self.client.get(
            reverse('prescription-list'),
            {'prescription_date': timezone.localdate().isoformat()},
        )
        invalid_filter = self.client.get(
            reverse('prescription-list'),
            {'visit_id': 'not-a-uuid'},
        )

        self.assertEqual(first_page.data['count'], 2)
        self.assertEqual(len(first_page.data['results']), 1)
        self.assertIsNotNone(first_page.data['next'])
        self.assertEqual(first_page.data['results'][0]['medicine_count'], 2)
        self.assertEqual(patient_filter.data['count'], 1)
        self.assertEqual(visit_filter.data['results'][0]['id'], second.data['id'])
        self.assertEqual(number_filter.data['results'][0]['id'], second.data['id'])
        self.assertIn(first.data['id'], [row['id'] for row in date_filter.data['results']])
        self.assertEqual(invalid_filter.status_code, status.HTTP_400_BAD_REQUEST)

    def test_inactive_doctor_membership_and_unapproved_hospital_are_denied(self):
        created = self.create_prescription()
        self.doctor_membership.status = HospitalMembership.Status.SUSPENDED
        self.doctor_membership.save(update_fields=('status', 'updated_at'))
        suspended_membership = self.client.get(reverse('prescription-list'))
        self.assertEqual(suspended_membership.status_code, status.HTTP_403_FORBIDDEN)

        self.doctor_membership.status = HospitalMembership.Status.ACTIVE
        self.doctor_membership.save(update_fields=('status', 'updated_at'))
        self.hospital.status = Hospital.Status.SUSPENDED
        self.hospital.save(update_fields=('status', 'updated_at'))
        suspended_hospital = self.client.get(
            reverse('prescription-detail', args=(created.data['id'],)),
        )
        self.assertEqual(suspended_hospital.status_code, status.HTTP_403_FORBIDDEN)


class PrescriptionNumberConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.doctor = User.objects.create_user(
            username='rx.concurrent',
            email='rx.concurrent@example.com',
            password=PASSWORD,
        )
        AccountProfile.objects.create(
            user=self.doctor,
            username='rx.concurrent',
            email='rx.concurrent@example.com',
            full_name='Concurrent Doctor',
            mobile='+919876543210',
        )
        self.hospital = Hospital.objects.create(
            name='Concurrent RX Hospital',
            phone='+912233445566',
            email='concurrent.rx.hospital@example.com',
            address='12 Main Road',
            village='Nandgaon',
            district='Pune',
            state='Maharashtra',
            pincode='411001',
            status=Hospital.Status.APPROVED,
            created_by=self.doctor,
        )
        membership = HospitalMembership.objects.create(
            hospital=self.hospital,
            user=self.doctor,
            status=HospitalMembership.Status.ACTIVE,
        )
        MembershipRole.objects.create(
            membership=membership,
            role=HospitalMembership.Role.DOCTOR,
        )
        patient = Patient.objects.create(
            hospital=self.hospital,
            sequence=1,
            patient_number=f'{self.hospital.hospital_code}-000001',
            full_name='Concurrent Patient',
            mobile='9876543210',
            created_by=self.doctor,
            updated_by=self.doctor,
        )
        self.hospital_id = self.hospital.pk
        self.doctor_id = self.doctor.pk
        self.visit_ids = []
        for sequence in range(1, 5):
            visit = Visit.objects.create(
                hospital=self.hospital,
                patient=patient,
                sequence=sequence,
                visit_number=f'{self.hospital.hospital_code}-V{sequence:06d}',
                assigned_doctor=self.doctor,
                status=Visit.Status.IN_PROGRESS,
                created_by=self.doctor,
                updated_by=self.doctor,
            )
            self.visit_ids.append(visit.pk)

    @skipUnlessDBFeature('has_select_for_update')
    def test_concurrent_prescriptions_get_distinct_hospital_numbers(self):
        worker_count = len(self.visit_ids)
        barrier = Barrier(worker_count)

        def create_prescription(index):
            close_old_connections()
            try:
                doctor = User.objects.get(pk=self.doctor_id)
                client = APIClient()
                client.force_authenticate(doctor)
                client.credentials(HTTP_X_HOSPITAL_ID=str(self.hospital_id))
                barrier.wait(timeout=10)
                response = client.post(
                    reverse('prescription-list'),
                    {
                        'visit_id': str(self.visit_ids[index]),
                        'medicine_items': [{
                            'medicine_name': f'Test medicine {index}',
                            'dosage': '1 unit',
                            'route': PrescriptionItem.Route.ORAL,
                            'frequency': PrescriptionItem.Frequency.ONCE_DAILY,
                            'duration_value': 1,
                            'duration_unit': PrescriptionItem.DurationUnit.DAYS,
                            'quantity': '1',
                            'quantity_unit': 'unit',
                        }],
                    },
                    format='json',
                )
                return response.status_code, response.data
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            results = list(executor.map(create_prescription, range(worker_count)))

        self.assertEqual(
            [result[0] for result in results],
            [status.HTTP_201_CREATED] * worker_count,
        )
        numbers = sorted(result[1]['prescription_number'] for result in results)
        self.assertEqual(numbers, [f'RX-{sequence:06d}' for sequence in range(1, worker_count + 1)])


class HospitalLogoApiTests(APITestCase):
    def setUp(self):
        self.media_directory = TemporaryDirectory()
        self.media_override = override_settings(MEDIA_ROOT=self.media_directory.name)
        self.media_override.enable()
        self.admin = User.objects.create_user(
            username='logo-admin',
            email='logo-admin@example.com',
            password=PASSWORD,
        )
        self.doctor = User.objects.create_user(
            username='logo-doctor',
            email='logo-doctor@example.com',
            password=PASSWORD,
        )
        self.hospital = self.create_hospital('Village Care Hospital')
        self.create_membership(
            self.hospital,
            self.admin,
            HospitalMembership.Role.HOSPITAL_ADMIN,
        )
        self.create_membership(
            self.hospital,
            self.doctor,
            HospitalMembership.Role.DOCTOR,
        )
        self.client.force_authenticate(self.admin)
        self.select_hospital(self.hospital)

    def tearDown(self):
        self.media_override.disable()
        self.media_directory.cleanup()
        super().tearDown()

    def create_hospital(self, name):
        return Hospital.objects.create(
            name=name,
            phone='+912233445566',
            email='logo-hospital@example.com',
            address='12 Main Road',
            village='Nandgaon',
            district='Pune',
            state='Maharashtra',
            pincode='411001',
            status=Hospital.Status.APPROVED,
            created_by=self.admin,
        )

    def create_membership(self, hospital, user, role):
        membership = HospitalMembership.objects.create(
            hospital=hospital,
            user=user,
            status=HospitalMembership.Status.ACTIVE,
            joined_at=timezone.now(),
        )
        MembershipRole.objects.create(membership=membership, role=role)
        return membership

    def select_hospital(self, hospital):
        self.client.credentials(HTTP_X_HOSPITAL_ID=str(hospital.id))

    def png_upload(self, filename='hospital-logo.png'):
        content = BytesIO()
        Image.new('RGB', (2, 2), 'white').save(content, format='PNG')
        return SimpleUploadedFile(filename, content.getvalue(), content_type='image/png')

    def test_admin_can_upload_logo_and_current_hospital_profile_is_scoped(self):
        url = reverse('hospital-logo')
        initial = self.client.get(url)
        self.assertEqual(initial.status_code, status.HTTP_200_OK)
        self.assertIsNone(initial.data['logo_url'])

        uploaded = self.client.patch(
            url,
            {'logo': self.png_upload()},
            format='multipart',
        )
        self.assertEqual(uploaded.status_code, status.HTTP_200_OK)
        self.assertIn(f'hospital-logos/{self.hospital.id}/', uploaded.data['logo_url'])
        self.assertEqual(uploaded.data['name'], self.hospital.name)

        second_hospital = self.create_hospital('Other Village Hospital')
        self.create_membership(
            second_hospital,
            self.admin,
            HospitalMembership.Role.HOSPITAL_ADMIN,
        )
        self.select_hospital(second_hospital)
        other_profile = self.client.get(url)
        self.assertEqual(other_profile.status_code, status.HTTP_200_OK)
        self.assertEqual(other_profile.data['name'], second_hospital.name)
        self.assertIsNone(other_profile.data['logo_url'])

    def test_only_hospital_admin_can_upload_logo_and_invalid_images_are_rejected(self):
        url = reverse('hospital-logo')
        self.client.force_authenticate(self.doctor)
        denied = self.client.patch(
            url,
            {'logo': self.png_upload()},
            format='multipart',
        )
        self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(self.admin)
        invalid = self.client.patch(
            url,
            {'logo': SimpleUploadedFile(
                'fake-logo.png',
                b'not-an-image',
                content_type='image/png',
            )},
            format='multipart',
        )
        self.assertEqual(invalid.status_code, status.HTTP_400_BAD_REQUEST)
        self.hospital.refresh_from_db()
        self.assertFalse(self.hospital.logo)
