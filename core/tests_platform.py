from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from core.models import AccountProfile, Hospital, HospitalMembership, MembershipRole

User = get_user_model()
STRONG_PASSWORD = 'PlatformSecure!4821'


class PlatformAdminApiTests(APITestCase):
    def setUp(self):
        self.platform_admin = User.objects.create_superuser(
            username='platform-owner',
            email='platform@example.com',
            password=STRONG_PASSWORD,
        )
        self.owner = User.objects.create_user(
            username='clinic-owner',
            email='owner@example.com',
            password=STRONG_PASSWORD,
            first_name='Clinic',
            last_name='Owner',
        )
        self.owner_profile = AccountProfile.objects.create(
            user=self.owner,
            username='clinic-owner',
            email='owner@example.com',
            full_name='Clinic Owner',
            mobile='+919876543210',
        )
        self.admin_client = self.client_class()
        self.admin_client.force_authenticate(self.platform_admin)
        self.owner_client = self.client_class()
        self.owner_client.force_authenticate(self.owner)

    def submit_hospital(self, name='Community Care Hospital'):
        return self.owner_client.post(
            reverse('hospital-applications'),
            {
                'name': name,
                'registration_number': 'REG-2026-001',
                'phone': '+912233445566',
                'email': 'hospital@example.com',
                'address': '12 Main Road',
                'village': 'Nandgaon',
                'district': 'Pune',
                'state': 'Maharashtra',
                'pincode': '411001',
            },
            format='json',
        )

    def test_profileless_superuser_can_login_and_reach_platform_api(self):
        login = self.client.post(
            reverse('auth-login'),
            {'identifier': 'platform-owner', 'password': STRONG_PASSWORD},
            format='json',
        )

        self.assertEqual(login.status_code, status.HTTP_200_OK)
        self.assertTrue(login.data['user']['is_superuser'])
        self.assertEqual(login.data['user']['role'], 'platform_admin')
        self.admin_client.credentials(HTTP_AUTHORIZATION=f"Bearer {login.data['access']}")
        overview = self.admin_client.get(reverse('platform-overview'))
        self.assertEqual(overview.status_code, status.HTTP_200_OK)

    def test_regular_user_cannot_access_platform_endpoints(self):
        response = self.owner_client.get(reverse('platform-overview'))

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_hospital_application_creates_pending_owner_membership(self):
        response = self.submit_hospital()

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        hospital = Hospital.objects.get(pk=response.data['id'])
        membership = HospitalMembership.objects.get(hospital=hospital, user=self.owner)
        self.assertEqual(hospital.status, Hospital.Status.PENDING)
        self.assertTrue(hospital.hospital_code.startswith('MR-'))
        self.assertEqual(membership.role, HospitalMembership.Role.HOSPITAL_ADMIN)
        self.assertEqual(membership.status, HospitalMembership.Status.PENDING_REVIEW)

    def test_only_platform_admin_can_approve_and_owner_membership_activates(self):
        application = self.submit_hospital()
        hospital_id = application.data['id']
        response = self.admin_client.post(
            reverse('platform-hospital-action', args=(hospital_id,)),
            {'action': 'approve', 'note': 'Registration checked.'},
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['status'], Hospital.Status.APPROVED)
        self.assertEqual(response.data['owner_email'], 'owner@example.com')
        owner_membership = HospitalMembership.objects.get(hospital_id=hospital_id, user=self.owner)
        self.assertEqual(owner_membership.status, HospitalMembership.Status.ACTIVE)
        self.assertIsNotNone(owner_membership.joined_at)

    def test_hospital_reject_suspend_activate_and_invalid_transition(self):
        pending = self.submit_hospital('Pending Clinic')
        pending_id = pending.data['id']
        rejected = self.admin_client.post(
            reverse('platform-hospital-action', args=(pending_id,)),
            {'action': 'reject', 'note': 'Registration details need correction.'},
            format='json',
        )
        self.assertEqual(rejected.data['status'], Hospital.Status.REJECTED)
        owner_membership = HospitalMembership.objects.get(hospital_id=pending_id, user=self.owner)
        self.assertEqual(owner_membership.status, HospitalMembership.Status.DECLINED)

        approved = self.submit_hospital('Approved Clinic')
        approved_id = approved.data['id']
        self.admin_client.post(
            reverse('platform-hospital-action', args=(approved_id,)),
            {'action': 'approve'},
            format='json',
        )
        suspended = self.admin_client.post(
            reverse('platform-hospital-action', args=(approved_id,)),
            {'action': 'suspend', 'note': 'Temporary review.'},
            format='json',
        )
        self.assertEqual(suspended.data['status'], Hospital.Status.SUSPENDED)
        activated = self.admin_client.post(
            reverse('platform-hospital-action', args=(approved_id,)),
            {'action': 'activate'},
            format='json',
        )
        self.assertEqual(activated.data['status'], Hospital.Status.APPROVED)
        invalid = self.admin_client.post(
            reverse('platform-hospital-action', args=(approved_id,)),
            {'action': 'reject'},
            format='json',
        )
        self.assertEqual(invalid.status_code, status.HTTP_400_BAD_REQUEST)

    def test_platform_admin_cannot_create_or_edit_hospital_staff_memberships(self):
        application = self.submit_hospital()
        hospital_id = application.data['id']
        self.admin_client.post(
            reverse('platform-hospital-action', args=(hospital_id,)),
            {'action': 'approve'},
            format='json',
        )
        owner_membership = HospitalMembership.objects.get(
            hospital_id=hospital_id,
            user=self.owner,
        )
        create = self.admin_client.post(
            '/api/platform/hospital-users/',
            {
                'hospital_id': hospital_id,
                'email': self.owner.email,
                'role': HospitalMembership.Role.DOCTOR,
            },
            format='json',
        )
        update = self.admin_client.patch(
            f'/api/platform/hospital-users/{owner_membership.id}/',
            {
                'role': HospitalMembership.Role.DOCTOR,
                'status': HospitalMembership.Status.SUSPENDED,
            },
            format='json',
        )
        self.assertEqual(create.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(update.status_code, status.HTTP_404_NOT_FOUND)
        owner_membership.refresh_from_db()
        self.assertEqual(owner_membership.status, HospitalMembership.Status.ACTIVE)
        self.assertEqual(
            list(owner_membership.role_assignments.values_list('role', flat=True)),
            [HospitalMembership.Role.HOSPITAL_ADMIN],
        )

    def test_platform_user_filters_and_summarizes_hospital_memberships(self):
        application = self.submit_hospital()
        pending_hospital_id = application.data['id']
        second_hospital = Hospital.objects.create(
            name='Northside Medical Centre',
            phone='+912233445577',
            email='northside@example.com',
            address='2 North Road',
            village='Nandgaon',
            district='Pune',
            state='Maharashtra',
            pincode='411002',
            status=Hospital.Status.APPROVED,
            created_by=self.owner,
        )
        active_membership = HospitalMembership.objects.create(
            hospital=second_hospital,
            user=self.owner,
            status=HospitalMembership.Status.ACTIVE,
            joined_at=timezone.now(),
        )
        MembershipRole.objects.create(
            membership=active_membership,
            role=HospitalMembership.Role.DOCTOR,
        )

        listing = self.admin_client.get(reverse('platform-users'))
        self.assertEqual(listing.status_code, status.HTTP_200_OK)
        self.assertEqual(len(listing.data), 1)
        self.assertEqual(len(listing.data[0]['memberships']), 2)

        filtered = self.admin_client.get(
            reverse('platform-users'),
            {
                'hospital_id': str(second_hospital.id),
                'role': HospitalMembership.Role.DOCTOR,
                'membership_status': HospitalMembership.Status.ACTIVE,
            },
        )
        self.assertEqual(filtered.status_code, status.HTTP_200_OK)
        self.assertEqual(len(filtered.data), 1)
        selected_membership = next(
            row for row in filtered.data[0]['memberships']
            if row['hospital_id'] == str(second_hospital.id)
        )
        self.assertEqual(
            selected_membership['hospital_name'],
            second_hospital.name,
        )
        self.assertEqual(
            selected_membership['roles'],
            [HospitalMembership.Role.DOCTOR],
        )
        self.assertEqual(
            selected_membership['status'],
            HospitalMembership.Status.ACTIVE,
        )

        mismatched_membership_filters = self.admin_client.get(
            reverse('platform-users'),
            {
                'hospital_id': pending_hospital_id,
                'role': HospitalMembership.Role.DOCTOR,
                'membership_status': HospitalMembership.Status.ACTIVE,
            },
        )
        self.assertEqual(mismatched_membership_filters.status_code, status.HTTP_200_OK)
        self.assertEqual(mismatched_membership_filters.data, [])

        searched = self.admin_client.get(
            reverse('platform-users'),
            {'search': 'Northside Medical Centre'},
        )
        self.assertEqual(searched.status_code, status.HTTP_200_OK)
        self.assertEqual(len(searched.data), 1)

        invalid_role = self.admin_client.get(
            reverse('platform-users'),
            {'role': 'platform_admin'},
        )
        self.assertEqual(invalid_role.status_code, status.HTTP_400_BAD_REQUEST)
        invalid_status = self.admin_client.get(
            reverse('platform-users'),
            {'membership_status': 'unknown'},
        )
        self.assertEqual(invalid_status.status_code, status.HTTP_400_BAD_REQUEST)

    def test_platform_user_api_edits_account_profiles(self):
        application = self.submit_hospital()
        self.admin_client.post(
            reverse('platform-hospital-action', args=(application.data['id'],)),
            {'action': 'approve'},
            format='json',
        )
        listing = self.admin_client.get(reverse('platform-users'))
        self.assertEqual(listing.status_code, status.HTTP_200_OK)
        self.assertEqual(len(listing.data[0]['memberships']), 1)
        self.assertNotIn('is_verified', listing.data[0])
        self.assertTrue(listing.data[0]['is_active'])
        self.assertEqual(
            listing.data[0]['memberships'][0]['status'],
            HospitalMembership.Status.ACTIVE,
        )
        profile_id = listing.data[0]['id']
        update = self.admin_client.patch(
            reverse('platform-user-detail', args=(profile_id,)),
            {
                'full_name': 'Clinic Owner Updated',
                'mobile': '+919876500000',
            },
            format='json',
        )
        self.assertEqual(update.status_code, status.HTTP_200_OK)
        self.owner_profile.refresh_from_db()
        self.owner.refresh_from_db()
        self.assertEqual(self.owner_profile.full_name, 'Clinic Owner Updated')
        self.assertEqual(self.owner_profile.mobile, '+919876500000')
        self.assertTrue(self.owner.is_active)

    def test_platform_user_api_rejects_account_status_and_verification_updates(self):
        response = self.admin_client.patch(
            reverse('platform-user-detail', args=(self.owner_profile.id,)),
            {'is_active': False, 'is_verified': True},
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.owner.refresh_from_db()
        self.owner_profile.refresh_from_db()
        self.assertTrue(self.owner.is_active)
        self.assertFalse(self.owner_profile.is_verified)
