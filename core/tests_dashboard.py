from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from core.models import (
    AccountProfile,
    Hospital,
    HospitalMembership,
    MembershipRole,
    StaffAuditLog,
    StaffInvitation,
)

User = get_user_model()
PASSWORD = 'DashboardSecure!3471'


class HospitalDashboardApiTests(TestCase):
    def setUp(self):
        self.owner = self.create_user('jaid.owner', 'jaid@example.com', 'Jaid Owner')
        self.hospital = self.create_hospital(
            name='Jaid Hospital',
            email='jaid.hospital@example.com',
            created_by=self.owner,
        )
        self.owner_membership = self.create_membership(
            self.hospital,
            self.owner,
            [HospitalMembership.Role.HOSPITAL_ADMIN],
        )
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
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

    def create_hospital(self, name, email, created_by, status=Hospital.Status.APPROVED):
        return Hospital.objects.create(
            name=name,
            phone='+912233445566',
            email=email,
            address='12 Main Road',
            village='Nandgaon',
            district='Pune',
            state='Maharashtra',
            pincode='411001',
            status=status,
            created_by=created_by,
        )

    def create_membership(self, hospital, user, roles, status=HospitalMembership.Status.ACTIVE):
        membership = HospitalMembership.objects.create(
            hospital=hospital,
            user=user,
            status=status,
            joined_at=timezone.now() if status == HospitalMembership.Status.ACTIVE else None,
        )
        MembershipRole.objects.bulk_create([
            MembershipRole(membership=membership, role=role)
            for role in roles
        ])
        return membership

    def test_admin_summary_aggregates_unique_staff_and_excludes_sensitive_audit_details(self):
        self.owner_membership.role_assignments.create(role=HospitalMembership.Role.DOCTOR)
        doctor = self.create_user('clinic.doctor', 'doctor@example.com', 'Clinic Doctor')
        self.create_membership(self.hospital, doctor, [HospitalMembership.Role.DOCTOR])

        invited = self.create_user('clinic.reception', 'reception@example.com', 'Clinic Reception', active=False)
        invited_membership = self.create_membership(
            self.hospital,
            invited,
            [HospitalMembership.Role.RECEPTIONIST],
            status=HospitalMembership.Status.INVITED,
        )
        StaffInvitation.objects.create(
            membership=invited_membership,
            token_hash='x' * 64,
            invited_by=self.owner,
            expires_at=timezone.now() + timedelta(hours=12),
        )
        expired_invited = self.create_user(
            'expired.reception',
            'expired.reception@example.com',
            'Expired Reception',
            active=False,
        )
        expired_membership = self.create_membership(
            self.hospital,
            expired_invited,
            [HospitalMembership.Role.RECEPTIONIST],
            status=HospitalMembership.Status.INVITED,
        )
        StaffInvitation.objects.create(
            membership=expired_membership,
            token_hash='y' * 64,
            invited_by=self.owner,
            expires_at=timezone.now() - timedelta(hours=12),
        )

        suspended = self.create_user('suspended.staff', 'suspended@example.com', 'Suspended Staff')
        self.create_membership(
            self.hospital,
            suspended,
            [HospitalMembership.Role.DOCTOR, HospitalMembership.Role.RECEPTIONIST],
            status=HospitalMembership.Status.SUSPENDED,
        )
        pending_review = self.create_user('pending.owner', 'pending@example.com', 'Pending Owner')
        self.create_membership(
            self.hospital,
            pending_review,
            [HospitalMembership.Role.HOSPITAL_ADMIN],
            status=HospitalMembership.Status.PENDING_REVIEW,
        )
        declined = self.create_user('declined.staff', 'declined@example.com', 'Declined Staff')
        self.create_membership(
            self.hospital,
            declined,
            [HospitalMembership.Role.DOCTOR],
            status=HospitalMembership.Status.DECLINED,
        )

        StaffAuditLog.objects.create(
            hospital=self.hospital,
            actor=self.owner,
            target_user=invited,
            action='staff_invited',
            details={'token': 'must-not-be-returned', 'roles': ['receptionist']},
        )
        StaffAuditLog.objects.create(
            hospital=self.hospital,
            actor=self.owner,
            target_user=doctor,
            action='unknown_sensitive_event',
            details={'password': 'must-not-be-returned'},
        )

        response = self.client.get(reverse('dashboard-summary'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['welcome_name'], 'Jaid Owner')
        self.assertEqual(response.data['hospital']['name'], 'Jaid Hospital')
        self.assertEqual(response.data['hospital']['email'], 'jaid.hospital@example.com')
        self.assertEqual(response.data['roles'], ['doctor', 'hospital_admin'])
        self.assertEqual(response.data['staff_summary'], {
            'total': 5,
            'active': 2,
            'inactive': 1,
            'doctors': 3,
            'receptionists': 3,
            'pending_invitations': 1,
        })
        self.assertEqual(len(response.data['recent_activity']), 1)
        activity = response.data['recent_activity'][0]
        self.assertEqual(activity['summary'], 'Sent a staff invitation')
        self.assertEqual(activity['target'], 'Clinic Reception')
        self.assertNotIn('details', activity)
        self.assertNotIn('token', str(response.data))
        self.assertNotIn('password', str(response.data))
        self.assertNotIn('total_patients', response.data)
        self.assertNotIn('today_visits', response.data)

    def test_dashboard_only_uses_the_selected_hospital(self):
        second_hospital = self.create_hospital(
            name='City Hospital',
            email='city.hospital@example.com',
            created_by=self.owner,
        )
        self.create_membership(
            second_hospital,
            self.owner,
            [HospitalMembership.Role.HOSPITAL_ADMIN],
        )
        city_doctor = self.create_user('city.doctor', 'city.doctor@example.com', 'City Doctor')
        self.create_membership(second_hospital, city_doctor, [HospitalMembership.Role.DOCTOR])

        first_response = self.client.get(reverse('dashboard-summary'))
        self.client.credentials(HTTP_X_HOSPITAL_ID=str(second_hospital.id))
        second_response = self.client.get(reverse('dashboard-summary'))

        self.assertEqual(first_response.status_code, 200)
        self.assertEqual(first_response.data['hospital']['name'], 'Jaid Hospital')
        self.assertEqual(first_response.data['staff_summary']['total'], 1)
        self.assertEqual(second_response.status_code, 200)
        self.assertEqual(second_response.data['hospital']['name'], 'City Hospital')
        self.assertEqual(second_response.data['staff_summary']['total'], 2)
        self.assertNotIn('Jaid Hospital', str(second_response.data))

    def test_non_admin_roles_get_hospital_overview_without_staff_admin_data(self):
        receptionist = self.create_user('frontdesk', 'frontdesk@example.com', 'Front Desk')
        self.create_membership(
            self.hospital,
            receptionist,
            [HospitalMembership.Role.RECEPTIONIST],
        )
        self.client.force_authenticate(receptionist)

        response = self.client.get(reverse('dashboard-summary'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['hospital']['name'], 'Jaid Hospital')
        self.assertEqual(response.data['roles'], ['receptionist'])
        self.assertIsNone(response.data['staff_summary'])
        self.assertEqual(response.data['recent_activity'], [])

    def test_hospital_with_only_its_admin_returns_real_zero_counts_and_empty_activity(self):
        response = self.client.get(reverse('dashboard-summary'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['staff_summary'], {
            'total': 1,
            'active': 1,
            'inactive': 0,
            'doctors': 0,
            'receptionists': 0,
            'pending_invitations': 0,
        })
        self.assertEqual(response.data['recent_activity'], [])

    def test_dashboard_requires_an_active_membership_for_an_approved_selected_hospital(self):
        anonymous_client = APIClient()
        anonymous_client.credentials(HTTP_X_HOSPITAL_ID=str(self.hospital.id))
        anonymous_response = anonymous_client.get(reverse('dashboard-summary'))
        self.assertEqual(anonymous_response.status_code, 401)

        self.client.credentials()
        no_selected_hospital = self.client.get(reverse('dashboard-summary'))
        self.assertEqual(no_selected_hospital.status_code, 403)

        other_hospital = self.create_hospital(
            name='Other Hospital',
            email='other.hospital@example.com',
            created_by=self.owner,
        )
        self.client.credentials(HTTP_X_HOSPITAL_ID=str(other_hospital.id))
        nonmember_response = self.client.get(reverse('dashboard-summary'))
        self.assertEqual(nonmember_response.status_code, 403)

        suspended_membership_user = self.create_user(
            'inactive.staff',
            'inactive@example.com',
            'Inactive Staff',
        )
        self.create_membership(
            self.hospital,
            suspended_membership_user,
            [HospitalMembership.Role.DOCTOR],
            status=HospitalMembership.Status.SUSPENDED,
        )
        self.client.force_authenticate(suspended_membership_user)
        self.client.credentials(HTTP_X_HOSPITAL_ID=str(self.hospital.id))
        suspended_response = self.client.get(reverse('dashboard-summary'))
        self.assertEqual(suspended_response.status_code, 403)

        self.client.force_authenticate(self.owner)
        self.hospital.status = Hospital.Status.SUSPENDED
        self.hospital.save(update_fields=('status', 'updated_at'))
        suspended_hospital_response = self.client.get(reverse('dashboard-summary'))
        self.assertEqual(suspended_hospital_response.status_code, 403)
