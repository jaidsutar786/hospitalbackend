import base64
import io
import json
from email.parser import BytesParser
from email.policy import default
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs

from django.core.exceptions import ImproperlyConfigured
from django.core.mail import EmailMultiAlternatives
from django.test import SimpleTestCase, override_settings

from core.email_backend import EmailDeliveryError, GmailApiEmailBackend


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def getcode(self):
        return 200

    def read(self):
        return self.body


@override_settings(
    GMAIL_API_CLIENT_ID='client-id',
    GMAIL_API_CLIENT_SECRET='client-secret',
    GMAIL_API_REFRESH_TOKEN='refresh-token',
    GMAIL_API_TIMEOUT_SECONDS=7,
    DEFAULT_FROM_EMAIL='MediRecord <clinic.sender@gmail.com>',
)
class GmailApiEmailBackendTests(SimpleTestCase):
    def test_refreshes_access_token_and_sends_encoded_mime_message(self):
        message = EmailMultiAlternatives(
            subject='Staff invitation',
            body='Activate your account using this link.',
            from_email=None,
            to=['staff@example.com'],
            reply_to=['support@example.com'],
        )
        message.attach_alternative('<p>Activate your account.</p>', 'text/html')

        with patch(
            'core.email_backend.urlopen',
            side_effect=[
                FakeResponse(b'{"access_token":"access-token","expires_in":3600}'),
                FakeResponse(b'{"id":"sent-message"}'),
            ],
        ) as urlopen:
            sent = GmailApiEmailBackend().send_messages([message])

        self.assertEqual(sent, 1)
        token_request = urlopen.call_args_list[0].args[0]
        self.assertEqual(token_request.full_url, 'https://oauth2.googleapis.com/token')
        self.assertEqual(token_request.get_method(), 'POST')
        token_form = parse_qs(token_request.data.decode('ascii'))
        self.assertEqual(token_form['client_id'], ['client-id'])
        self.assertEqual(token_form['client_secret'], ['client-secret'])
        self.assertEqual(token_form['refresh_token'], ['refresh-token'])
        self.assertEqual(token_form['grant_type'], ['refresh_token'])

        send_request = urlopen.call_args_list[1].args[0]
        self.assertEqual(
            send_request.full_url,
            'https://gmail.googleapis.com/gmail/v1/users/me/messages/send',
        )
        self.assertEqual(send_request.get_method(), 'POST')
        self.assertEqual(send_request.get_header('Authorization'), 'Bearer access-token')
        self.assertEqual(urlopen.call_args_list[0].kwargs['timeout'], 7)
        self.assertEqual(urlopen.call_args_list[1].kwargs['timeout'], 7)
        raw_message = json.loads(send_request.data)['raw']
        decoded = base64.urlsafe_b64decode(raw_message + '=' * (-len(raw_message) % 4))
        mime_message = BytesParser(policy=default).parsebytes(decoded)
        self.assertEqual(str(mime_message['From']), 'MediRecord <clinic.sender@gmail.com>')
        self.assertEqual(str(mime_message['To']), 'staff@example.com')
        self.assertEqual(str(mime_message['Reply-To']), 'support@example.com')
        self.assertEqual(mime_message.get_body(preferencelist=('plain',)).get_content().strip(),
                         'Activate your account using this link.')
        self.assertEqual(mime_message.get_body(preferencelist=('html',)).get_content().strip(),
                         '<p>Activate your account.</p>')
        self.assertNotIn('client-secret', send_request.data.decode('utf-8'))
        self.assertNotIn('refresh-token', send_request.data.decode('utf-8'))

    @override_settings(GMAIL_API_REFRESH_TOKEN='')
    def test_requires_oauth_configuration(self):
        message = EmailMultiAlternatives(
            subject='Test',
            body='Test',
            from_email='MediRecord <clinic.sender@gmail.com>',
            to=['staff@example.com'],
        )

        with patch('core.email_backend.urlopen') as urlopen:
            with self.assertRaisesMessage(ImproperlyConfigured, 'GMAIL_API_REFRESH_TOKEN'):
                GmailApiEmailBackend().send_messages([message])

        urlopen.assert_not_called()

    def test_gmail_api_http_error_is_sanitized(self):
        message = EmailMultiAlternatives(
            subject='Test',
            body='Sensitive activation link',
            from_email='MediRecord <clinic.sender@gmail.com>',
            to=['staff@example.com'],
        )
        provider_response = b'private Google response with account details'
        failure = HTTPError(
            'https://gmail.googleapis.com/gmail/v1/users/me/messages/send',
            403,
            'Forbidden',
            None,
            io.BytesIO(provider_response),
        )

        with patch(
            'core.email_backend.urlopen',
            side_effect=[FakeResponse(b'{"access_token":"access-token"}'), failure],
        ):
            with self.assertRaisesRegex(EmailDeliveryError, 'Gmail API returned HTTP 403') as raised:
                GmailApiEmailBackend().send_messages([message])

        self.assertNotIn('private Google response', str(raised.exception))
        self.assertNotIn('Sensitive activation link', str(raised.exception))

    def test_oauth_connection_error_does_not_expose_provider_details(self):
        message = EmailMultiAlternatives(
            subject='Test',
            body='Test',
            from_email='MediRecord <clinic.sender@gmail.com>',
            to=['staff@example.com'],
        )

        with patch(
            'core.email_backend.urlopen',
            side_effect=URLError('private network detail'),
        ):
            with self.assertRaisesRegex(EmailDeliveryError, 'Could not connect to Google OAuth') as raised:
                GmailApiEmailBackend().send_messages([message])

        self.assertNotIn('private network detail', str(raised.exception))
