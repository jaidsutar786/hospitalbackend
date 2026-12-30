import hashlib
import re
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from core.models import (
    AccountProfile,
    Hospital,
    HospitalMembership,
    MembershipRole,
    StaffAuditLog,
    StaffInvitation,
)

User = get_user_model()
ADMIN_PASSWORD = 'ClinicSecure!9027'
STAFF_PASSWORD = 'StaffSecure!3471'


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class HospitalStaffApiTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user(
            username='jaid.owner',
            email='jaid@example.com',
            password=ADMIN_PASSWORD,
        )
        AccountProfile.objects.create(
            user=self.owner,
            username='jaid.owner',
            email='jaid@example.com',
            full_name='Jaid Owner',
            mobile='+919876543210',
        )
        self.hospital = Hospital.objects.create(
            name='Jaid Hospital',
            phone='+912233445566',
            email='hospital@example.com',
            address='12 Main Road',
            village='Nandgaon',
            district='Pune',
            state='Maharashtra',
            pincode='411001',
            status=Hospital.Status.APPROVED,
            created_by=self.owner,
        )
        self.owner_membership = HospitalMembership.objects.create(
            hospital=self.hospital,
            user=self.owner,
            status=HospitalMembership.Status.ACTIVE,
            joined_at=timezone.now(),
        )
        MembershipRole.objects.create(
            membership=self.owner_membership,
            role=HospitalMembership.Role.HOSPITAL_ADMIN,
        )
        self.owner_client = self.client_class()
        self.owner_client.force_authenticate(self.owner)
        self.owner_client.credentials(HTTP_X_HOSPITAL_ID=str(self.hospital.id))

    def invite(self, **overrides):
        values = {
            'full_name': 'Rahul Reception',
            'username': 'rahul.reception',
            'email': 'rahul@example.com',
            'mobile': '+919111111111',
            'roles': ['receptionist'],
        }
        values.update(overrides)
        return self.owner_client.post(reverse('staff'), values, format='json')

    def activation_values(self, invitation):
        match = re.search(
            r'http://localhost:5173/activate-invitation\?[^\s]+',
            mail.outbox[-1].body,
        )
        self.assertIsNotNone(match)
        query = parse_qs(urlparse(match.group(0)).query)
        return {
            'invitation_id': str(invitation.id),
            'token': query['token'][0],
        }

    def test_staff_account_is_created_inactive_and_activated_by_one_time_link(self):
        response = self.invite()

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        user = User.objects.get(username='rahul.reception')
        profile = AccountProfile.objects.get(user=user)
        membership = HospitalMembership.objects.get(hospital=self.hospital, user=user)
        invitation = StaffInvitation.objects.get(membership=membership)
        self.assertFalse(user.is_active)
        self.assertFalse(user.has_usable_password())
        self.assertEqual(profile.email, 'rahul@example.com')
        self.assertEqual(
            list(membership.role_assignments.values_list('role', flat=True)),
            [HospitalMembership.Role.RECEPTIONIST],
        )
        self.assertNotIn(invitation.token_hash, mail.outbox[-1].body)
        self.assertNotIn('token', response.data)
        inactive_login = self.client.post(
            reverse('auth-login'),
            {'identifier': 'rahul.reception', 'password': STAFF_PASSWORD},
            format='json',
        )
        self.assertEqual(inactive_login.status_code, status.HTTP_400_BAD_REQUEST)

        activation = self.activation_values(invitation)
        invalid = self.client.post(
            reverse('staff-invitation-accept'),
            {**activation, 'token': 'invalid-token', 'new_password': STAFF_PASSWORD},
            format='json',
        )
        self.assertEqual(invalid.status_code, status.HTTP_400_BAD_REQUEST)
        accepted = self.client.post(
            reverse('staff-invitation-accept'),
            {**activation, 'new_password': STAFF_PASSWORD},
            format='json',
        )
        self.assertEqual(accepted.status_code, status.HTTP_200_OK)

        user.refresh_from_db()
        invitation.refresh_from_db()
        membership.refresh_from_db()
        self.assertTrue(user.is_active)
        self.assertTrue(user.check_password(STAFF_PASSWORD))
        self.assertEqual(invitation.status, StaffInvitation.Status.ACCEPTED)
        self.assertEqual(membership.status, HospitalMembership.Status.ACTIVE)
        login = self.client.post(
            reverse('auth-login'),
            {'identifier': 'rahul.reception', 'password': STAFF_PASSWORD},
            format='json',
        )
        self.assertEqual(login.status_code, status.HTTP_200_OK)
        receptionist_client = self.client_class()
        receptionist_client.force_authenticate(user)
        receptionist_client.credentials(HTTP_X_HOSPITAL_ID=str(self.hospital.id))
        denied = receptionist_client.get(reverse('staff'))
        self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)
        self.owner_client.patch(
            reverse('staff-detail', args=(membership.id,)),
            {'status': HospitalMembership.Status.SUSPENDED},
            format='json',
        )
        suspended_denied = receptionist_client.get(reverse('staff'))
        self.assertEqual(suspended_denied.status_code, status.HTTP_403_FORBIDDEN)
        self.assertTrue(
            StaffAuditLog.objects.filter(
                hospital=self.hospital,
                action='staff_invitation_accepted',
                target_user=user,
            ).exists()
        )

    def test_platform_admin_cannot_manage_hospital_staff(self):
        platform_admin = User.objects.create_superuser(
            username='platform-admin',
            email='platform-admin@example.com',
            password=STAFF_PASSWORD,
        )
        platform_client = self.client_class()
        platform_client.force_authenticate(platform_admin)
        platform_client.credentials(HTTP_X_HOSPITAL_ID=str(self.hospital.id))

        listing = platform_client.get(reverse('staff'))
        invitation = platform_client.post(
            reverse('staff-invitations'),
            {},
            format='json',
        )

        self.assertEqual(listing.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(invitation.status_code, status.HTTP_403_FORBIDDEN)

    def test_owner_can_add_doctor_role_without_losing_hospital_admin_role(self):
        escalation = self.owner_client.patch(
            reverse('staff-detail', args=(self.owner_membership.id,)),
            {'roles': [HospitalMembership.Role.HOSPITAL_ADMIN]},
            format='json',
        )
        self.assertEqual(escalation.status_code, status.HTTP_400_BAD_REQUEST)

        response = self.owner_client.patch(
            reverse('staff-detail', args=(self.owner_membership.id,)),
            {'roles': [HospitalMembership.Role.DOCTOR]},
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertCountEqual(
            response.data['roles'],
            [HospitalMembership.Role.HOSPITAL_ADMIN, HospitalMembership.Role.DOCTOR],
        )
        self.owner_membership.refresh_from_db()
        self.assertEqual(self.owner_membership.user_id, self.owner.id)
        self.assertEqual(HospitalMembership.objects.filter(user=self.owner).count(), 1)

    def test_only_hospital_admin_can_list_staff_and_cross_hospital_records_are_hidden(self):
        second_hospital = Hospital.objects.create(
            name='City Hospital',
            phone='+912233445577',
            email='city@example.com',
            address='1 City Road',
            village='Pune',
            district='Pune',
            state='Maharashtra',
            pincode='411002',
            status=Hospital.Status.APPROVED,
            created_by=self.owner,
        )
        second_membership = HospitalMembership.objects.create(
            hospital=second_hospital,
            user=self.owner,
            status=HospitalMembership.Status.ACTIVE,
            joined_at=timezone.now(),
        )
        MembershipRole.objects.create(
            membership=second_membership,
            role=HospitalMembership.Role.HOSPITAL_ADMIN,
        )
        other_user = User.objects.create_user(
            username='city.doctor',
            email='city.doctor@example.com',
            password=STAFF_PASSWORD,
        )
        AccountProfile.objects.create(
            user=other_user,
            username='city.doctor',
            email='city.doctor@example.com',
            full_name='City Doctor',
            mobile='+919222222222',
        )
        other_membership = HospitalMembership.objects.create(
            hospital=second_hospital,
            user=other_user,
            status=HospitalMembership.Status.ACTIVE,
            joined_at=timezone.now(),
        )
        MembershipRole.objects.create(
            membership=other_membership,
            role=HospitalMembership.Role.DOCTOR,
        )

        hidden = self.owner_client.get(reverse('staff-detail', args=(other_membership.id,)))
        self.assertEqual(hidden.status_code, status.HTTP_404_NOT_FOUND)

        self.owner_client.credentials()
        no_context = self.owner_client.get(reverse('staff'))
        self.assertEqual(no_context.status_code, status.HTTP_403_FORBIDDEN)

        doctor_client = self.client_class()
        doctor_client.force_authenticate(other_user)
        doctor_client.credentials(HTTP_X_HOSPITAL_ID=str(second_hospital.id))
        denied = doctor_client.get(reverse('staff'))
        self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)

    def test_selected_hospital_is_validated_and_membership_roles_are_hospital_specific(self):
        other_hospital = Hospital.objects.create(
            name='City Hospital',
            phone='+912233445577',
            email='city@example.com',
            address='1 City Road',
            village='Pune',
            district='Pune',
            state='Maharashtra',
            pincode='411002',
            status=Hospital.Status.APPROVED,
            created_by=self.owner,
        )
        other_membership = HospitalMembership.objects.create(
            hospital=other_hospital,
            user=self.owner,
            status=HospitalMembership.Status.ACTIVE,
            joined_at=timezone.now(),
        )
        MembershipRole.objects.create(
            membership=other_membership,
            role=HospitalMembership.Role.DOCTOR,
        )

        selected = self.owner_client.post(
            reverse('select-hospital'),
            {'hospital_id': str(other_hospital.id)},
            format='json',
        )
        self.assertEqual(selected.status_code, status.HTTP_200_OK)
        self.assertEqual(selected.data['roles'], [HospitalMembership.Role.DOCTOR])

        memberships = self.owner_client.get(reverse('my-hospital-memberships'))
        self.assertEqual(memberships.status_code, status.HTTP_200_OK)
        self.assertEqual(len(memberships.data), 2)

        self.owner_client.force_authenticate(self.owner)
        self.owner_client.credentials(HTTP_X_HOSPITAL_ID='00000000-0000-0000-0000-000000000001')
        invalid_context = self.owner_client.get(reverse('staff'))
        self.assertEqual(invalid_context.status_code, status.HTTP_403_FORBIDDEN)

    def test_duplicate_membership_cannot_be_created_and_revoked_or_expired_links_fail(self):
        duplicate = self.invite(
            full_name='Jaid Owner',
            username='jaid.owner',
            email='jaid@example.com',
            mobile='+919876543210',
            roles=['doctor'],
        )
        self.assertEqual(duplicate.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(HospitalMembership.objects.filter(user=self.owner, hospital=self.hospital).count(), 1)

        revoked_create = self.invite()
        self.assertEqual(revoked_create.status_code, status.HTTP_201_CREATED)
        revoked_membership = HospitalMembership.objects.get(user__username='rahul.reception')
        revoked = StaffInvitation.objects.get(membership=revoked_membership)
        revoked_activation = self.activation_values(revoked)
        revoke_response = self.owner_client.post(
            reverse('staff-invitation-action'),
            {'invitation_id': str(revoked.id), 'action': 'revoke'},
            format='json',
        )
        self.assertEqual(revoke_response.status_code, status.HTTP_200_OK)
        accepted_revoked = self.client.post(
            reverse('staff-invitation-accept'),
            {**revoked_activation, 'new_password': STAFF_PASSWORD},
            format='json',
        )
        self.assertEqual(accepted_revoked.status_code, status.HTTP_400_BAD_REQUEST)

        expired_create = self.invite(
            full_name='Amit Doctor',
            username='amit.doctor',
            email='amit@example.com',
            mobile='+919333333333',
            roles=['doctor'],
        )
        self.assertEqual(expired_create.status_code, status.HTTP_201_CREATED)
        expired_membership = HospitalMembership.objects.get(user__username='amit.doctor')
        expired = StaffInvitation.objects.get(membership=expired_membership)
        expired.expires_at = timezone.now() - timedelta(minutes=1)
        expired.save(update_fields=('expires_at',))
        expired_activation = self.activation_values(expired)
        accepted_expired = self.client.post(
            reverse('staff-invitation-accept'),
            {**expired_activation, 'new_password': STAFF_PASSWORD},
            format='json',
        )
        self.assertEqual(accepted_expired.status_code, status.HTTP_400_BAD_REQUEST)

