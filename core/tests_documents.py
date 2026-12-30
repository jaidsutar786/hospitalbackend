from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from rest_framework import status
from rest_framework.test import APITransactionTestCase

from core.models import (
    AccountProfile,
    Hospital,
    HospitalMembership,
    MembershipRole,
    Patient,
    PatientDocument,
    PatientDocumentAccessLog,
    Visit,
)

User = get_user_model()


class PatientDocumentApiTests(APITransactionTestCase):
    def setUp(self):
        self.private_directory = TemporaryDirectory()
        self.media_directory = TemporaryDirectory()
        self.settings_override = override_settings(
            PRIVATE_DOCUMENT_ROOT=self.private_directory.name,
            MEDIA_ROOT=self.media_directory.name,
        )
        self.settings_override.enable()
        self.admin = self.create_user('doc-admin', 'doc-admin@example.com')
        self.doctor = self.create_user('doc-doctor', 'doc-doctor@example.com')
        self.other_doctor = self.create_user('doc-other', 'doc-other@example.com')
        self.receptionist = self.create_user('doc-reception', 'doc-reception@example.com')
        self.hospital = self.create_hospital(self.admin, 'Document Clinic')
        self.add_membership(self.admin, HospitalMembership.Role.HOSPITAL_ADMIN)
        self.add_membership(self.doctor, HospitalMembership.Role.DOCTOR)
        self.add_membership(self.other_doctor, HospitalMembership.Role.DOCTOR)
        self.add_membership(self.receptionist, HospitalMembership.Role.RECEPTIONIST)
        self.patient = Patient.objects.create(
            hospital=self.hospital,
            sequence=1,
            patient_number=f'{self.hospital.hospital_code}-000001',
            full_name='Private Patient',
            mobile='9876543210',
            created_by=self.admin,
            updated_by=self.admin,
        )
        self.visit = Visit.objects.create(
            hospital=self.hospital,
            patient=self.patient,
            sequence=1,
            visit_number=f'{self.hospital.hospital_code}-V000001',
            assigned_doctor=self.doctor,
            created_by=self.admin,
            updated_by=self.admin,
        )
        self.client.force_authenticate(self.admin)
        self.select_hospital(self.hospital)

    def tearDown(self):
        self.settings_override.disable()
        self.private_directory.cleanup()
        self.media_directory.cleanup()
        super().tearDown()

    def create_user(self, username, email):
        user = User.objects.create_user(username=username, email=email, password='DocSecure!7341')
        AccountProfile.objects.create(
            user=user,
            username=username,
            email=email,
            full_name=username,
            mobile='+919876543210',
        )
        return user

    def create_hospital(self, owner, name):
        return Hospital.objects.create(
            name=name,
            phone='+912233445566',
            email=f'{name.lower().replace(" ", ".")}@example.com',
            address='12 Main Road',
            village='Nandgaon',
            district='Pune',
            state='Maharashtra',
            pincode='411001',
            status=Hospital.Status.APPROVED,
            created_by=owner,
        )

    def add_membership(self, user, role, hospital=None):
        membership = HospitalMembership.objects.create(
            hospital=hospital or self.hospital,
            user=user,
            status=HospitalMembership.Status.ACTIVE,
            joined_at=timezone.now(),
        )
        MembershipRole.objects.create(membership=membership, role=role)
        return membership

    def select_hospital(self, hospital):
        self.client.credentials(HTTP_X_HOSPITAL_ID=str(hospital.id))

    def pdf_upload(self, name='scan.pdf', contents=b'%PDF-1.7\nsafe test file'):
        return SimpleUploadedFile(name, contents, content_type='application/pdf')

    def upload(self, **values):
        return self.client.post(
            reverse('patient-documents', args=[self.patient.id]),
            {'file': self.pdf_upload(), **values},
            format='multipart',
        )

    def test_admin_upload_lists_only_metadata_and_downloads_as_private_attachment(self):
        uploaded = self.upload(visit_id=str(self.visit.id))

        self.assertEqual(uploaded.status_code, status.HTTP_201_CREATED, uploaded.data)
        document = PatientDocument.objects.get(pk=uploaded.data['id'])
        self.assertTrue(document.file.storage.exists(document.file.name))
        self.assertNotIn(self.media_directory.name, document.file.path)
        self.assertNotIn('file', uploaded.data)
        with self.assertRaises(ValueError):
            document.file.url
        self.assertEqual(
            PatientDocumentAccessLog.objects.filter(
                document=document,
                action=PatientDocumentAccessLog.Action.UPLOADED,
            ).count(),
            1,
        )

        listing = self.client.get(reverse('patient-documents', args=[self.patient.id]))
        self.assertEqual(listing.status_code, status.HTTP_200_OK)
        self.assertNotIn('file', listing.data[0])
        self.assertNotIn('url', listing.data[0])

        downloaded = self.client.get(
            reverse('patient-document-download', args=[document.id]),
        )
        self.assertEqual(downloaded.status_code, status.HTTP_200_OK)
        self.assertEqual(b''.join(downloaded.streaming_content), b'%PDF-1.7\nsafe test file')
        self.assertIn('attachment', downloaded['Content-Disposition'])
        self.assertEqual(downloaded['Cache-Control'], 'private, no-store')
        downloaded.close()
        self.assertEqual(
            PatientDocumentAccessLog.objects.filter(
                document=document,
                action=PatientDocumentAccessLog.Action.DOWNLOADED,
            ).count(),
            1,
        )

    def test_rejects_mismatched_and_oversized_uploads(self):
        endpoint = reverse('patient-documents', args=[self.patient.id])
        mismatched = self.client.post(
            endpoint,
            {'file': SimpleUploadedFile('scan.pdf', b'not a PDF')},
            format='multipart',
        )
        oversized = self.client.post(
            endpoint,
            {'file': self.pdf_upload(contents=b'%PDF-' + b'x' * (10 * 1024 * 1024))},
            format='multipart',
        )

        self.assertEqual(mismatched.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(oversized.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(PatientDocument.objects.count(), 0)

    def test_receptionist_cannot_access_patient_documents(self):
        self.upload()
        self.client.force_authenticate(self.receptionist)
        listing = self.client.get(reverse('patient-documents', args=[self.patient.id]))
        self.assertEqual(listing.status_code, status.HTTP_403_FORBIDDEN)

    def test_doctors_can_access_only_documents_linked_to_their_assigned_visit(self):
        uploaded = self.upload(visit_id=str(self.visit.id))
        document_id = uploaded.data['id']
        self.client.force_authenticate(self.doctor)
        allowed = self.client.get(reverse('patient-document-download', args=[document_id]))
        self.assertEqual(allowed.status_code, status.HTTP_200_OK)
        allowed.close()

        self.client.force_authenticate(self.other_doctor)
        denied = self.client.get(reverse('patient-document-download', args=[document_id]))
        self.assertEqual(denied.status_code, status.HTTP_404_NOT_FOUND)

    def test_patient_document_cannot_be_accessed_from_another_hospital_context(self):
        uploaded = self.upload(visit_id=str(self.visit.id))
        other_hospital = self.create_hospital(self.admin, 'Other Document Clinic')
        self.add_membership(self.admin, HospitalMembership.Role.HOSPITAL_ADMIN, other_hospital)
        self.select_hospital(other_hospital)

        response = self.client.get(
            reverse('patient-document-download', args=[uploaded.data['id']]),
        )
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_doctor_upload_requires_an_assigned_visit(self):
        self.client.force_authenticate(self.doctor)
        response = self.upload()
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(PatientDocument.objects.count(), 0)
