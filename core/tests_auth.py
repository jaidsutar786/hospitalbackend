import re
from urllib.parse import parse_qs, urlparse

from django.contrib.auth import get_user_model
from django.core import mail
from django.conf import settings
from django.test import override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from core.models import AccountProfile

User = get_user_model()
STRONG_PASSWORD = 'ClinicSecure!9027'


class AuthenticationApiTests(APITestCase):
    def setUp(self):
        self.register_url = reverse('auth-register')
        self.login_url = reverse('auth-login')
        self.registration_data = {
            'full_name': 'Asha Patel',
            'username': 'asha.clinic',
            'email': 'Asha@example.com',
            'mobile': '+919876543210',
            'password': STRONG_PASSWORD,
        }

    def register_account(self):
        return self.client.post(self.register_url, self.registration_data, format='json')

    def test_registration_creates_hashed_password_and_account_profile(self):
        response = self.register_account()

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        user = User.objects.get(email='asha@example.com')
        profile = AccountProfile.objects.get(user=user)
        self.assertTrue(user.check_password(STRONG_PASSWORD))
        self.assertNotEqual(user.password, STRONG_PASSWORD)
        self.assertEqual(profile.full_name, 'Asha Patel')
        self.assertEqual(profile.username, 'asha.clinic')

    def test_duplicate_email_is_rejected_case_insensitively(self):
        self.register_account()
        duplicate = {
            **self.registration_data,
            'username': 'asha.second',
            'email': 'ASHA@EXAMPLE.COM',
        }

        response = self.client.post(self.register_url, duplicate, format='json')

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(AccountProfile.objects.count(), 1)

    def test_password_must_pass_django_validators(self):
        weak_password = {**self.registration_data, 'password': 'password'}

        response = self.client.post(self.register_url, weak_password, format='json')

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(User.objects.filter(email='asha@example.com').exists())

    def test_login_accepts_email_or_username_and_me_requires_access_token(self):
        self.register_account()

        for identifier in ('asha@example.com', 'asha.clinic'):
            with self.subTest(identifier=identifier):
                response = self.client.post(
                    self.login_url,
                    {'identifier': identifier, 'password': STRONG_PASSWORD},
                    format='json',
                )
                self.assertEqual(response.status_code, status.HTTP_200_OK)
                self.assertIn('access', response.data)
                self.assertNotIn('refresh', response.data)
                self.assertTrue(response.cookies[settings.AUTH_REFRESH_COOKIE_NAME]['httponly'])
                self.assertEqual(response.data['user']['email'], 'asha@example.com')

        unauthorized = self.client.get(reverse('current-account'))
        self.assertEqual(unauthorized.status_code, status.HTTP_401_UNAUTHORIZED)

    @override_settings(
        CORS_ALLOWED_ORIGINS=['https://medicorem.netlify.app'],
        CORS_ALLOW_CREDENTIALS=True,
        CORS_ALLOW_HEADERS=('authorization', 'content-type', 'x-hospital-id'),
    )
    def test_preflight_allows_netlify_origin_credentials_and_hospital_header(self):
        response = self.client.options(
            self.login_url,
            HTTP_ORIGIN='https://medicorem.netlify.app',
            HTTP_ACCESS_CONTROL_REQUEST_METHOD='POST',
            HTTP_ACCESS_CONTROL_REQUEST_HEADERS='authorization,content-type,x-hospital-id',
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            response['Access-Control-Allow-Origin'],
            'https://medicorem.netlify.app',
        )
        self.assertEqual(response['Access-Control-Allow-Credentials'], 'true')
        self.assertIn('x-hospital-id', response['Access-Control-Allow-Headers'])

    @override_settings(DEBUG=False, AUTH_REFRESH_COOKIE_SAMESITE='None')
    def test_refresh_cookie_supports_cross_site_https_frontend(self):
        self.register_account()

        response = self.client.post(
            self.login_url,
            {'identifier': 'asha.clinic', 'password': STRONG_PASSWORD},
            format='json',
        )

        cookie = response.cookies[settings.AUTH_REFRESH_COOKIE_NAME]
        self.assertEqual(cookie['samesite'], 'None')
        self.assertTrue(cookie['secure'])

    def test_refresh_rotates_tokens_and_logout_blacklists_refresh(self):
        self.register_account()
        login = self.client.post(
            self.login_url,
            {'identifier': 'asha.clinic', 'password': STRONG_PASSWORD},
            format='json',
        )
        self.assertEqual(login.status_code, status.HTTP_200_OK)
        old_refresh = login.cookies[settings.AUTH_REFRESH_COOKIE_NAME].value
        refresh_response = self.client.post(
            reverse('token-refresh'),
            format='json',
        )

        self.assertEqual(refresh_response.status_code, status.HTTP_200_OK)
        self.assertIn('access', refresh_response.data)
        new_refresh = refresh_response.cookies[settings.AUTH_REFRESH_COOKIE_NAME].value
        self.assertNotEqual(new_refresh, old_refresh)

        old_session = self.client_class()
        old_session.cookies[settings.AUTH_REFRESH_COOKIE_NAME] = old_refresh
        old_token_response = old_session.post(reverse('token-refresh'), format='json')
        self.assertEqual(old_token_response.status_code, status.HTTP_400_BAD_REQUEST)

        logout_response = self.client.post(reverse('auth-logout'), format='json')
        self.assertEqual(logout_response.status_code, status.HTTP_205_RESET_CONTENT)
        rejected_refresh = self.client.post(
            reverse('token-refresh'),
            format='json',
        )
        self.assertEqual(rejected_refresh.status_code, status.HTTP_401_UNAUTHORIZED)

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    def test_password_reset_email_and_single_use_token(self):
        self.register_account()
        request_response = self.client.post(
            reverse('password-reset'),
            {'email': 'ASHA@example.com'},
            format='json',
        )

        self.assertEqual(request_response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(mail.outbox), 1)
        reset_url = re.search(r'http://localhost:5173/reset-password\?([^\s]+)', mail.outbox[0].body)
        self.assertIsNotNone(reset_url)
        parameters = parse_qs(urlparse('?' + reset_url.group(1)).query)
        reset_response = self.client.post(
            reverse('password-reset-confirm'),
            {
                'uid': parameters['uid'][0],
                'token': parameters['token'][0],
                'new_password': 'NewClinicSecure!3471',
            },
            format='json',
        )

        self.assertEqual(reset_response.status_code, status.HTTP_200_OK)
        user = User.objects.get(email='asha@example.com')
        self.assertTrue(user.check_password('NewClinicSecure!3471'))

        replay_response = self.client.post(
            reverse('password-reset-confirm'),
            {
                'uid': parameters['uid'][0],
                'token': parameters['token'][0],
                'new_password': 'AnotherClinicSecure!3471',
            },
            format='json',
        )
        self.assertEqual(replay_response.status_code, status.HTTP_400_BAD_REQUEST)

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    def test_password_reset_response_does_not_disclose_unknown_email(self):
        response = self.client.post(
            reverse('password-reset'),
            {'email': 'missing@example.com'},
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(mail.outbox), 0)
