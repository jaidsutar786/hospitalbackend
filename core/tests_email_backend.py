import io
import json
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from django.core.exceptions import ImproperlyConfigured
from django.core.mail import EmailMultiAlternatives
from django.test import SimpleTestCase, override_settings

from core.email_backend import EmailDeliveryError, ResendEmailBackend


class FakeResponse:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def getcode(self):
        return 200

    def read(self):
        return b'{"id":"email-id"}'


@override_settings(
    RESEND_API_KEY='re_test_key',
    RESEND_API_TIMEOUT_SECONDS=7,
    DEFAULT_FROM_EMAIL='MediRecord <invites@example.com>',
)
class ResendEmailBackendTests(SimpleTestCase):
    def test_posts_message_to_resend_over_https(self):
        message = EmailMultiAlternatives(
            subject='Staff invitation',
            body='Activate your account using this link.',
            from_email=None,
            to=['staff@example.com'],
            reply_to=['support@example.com'],
        )
        message.attach_alternative('<p>Activate your account.</p>', 'text/html')

        with patch('core.email_backend.urlopen', return_value=FakeResponse()) as urlopen:
            sent = ResendEmailBackend().send_messages([message])

        self.assertEqual(sent, 1)
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, 'https://api.resend.com/emails')
        self.assertEqual(request.get_method(), 'POST')
        self.assertEqual(request.get_header('Authorization'), 'Bearer re_test_key')
        self.assertEqual(urlopen.call_args.kwargs['timeout'], 7)
        payload = json.loads(request.data)
        self.assertEqual(payload['from'], 'MediRecord <invites@example.com>')
        self.assertEqual(payload['to'], ['staff@example.com'])
        self.assertEqual(payload['text'], 'Activate your account using this link.')
        self.assertEqual(payload['html'], '<p>Activate your account.</p>')
        self.assertEqual(payload['reply_to'], ['support@example.com'])
        self.assertNotIn('re_test_key', request.data.decode('utf-8'))

    @override_settings(RESEND_API_KEY='')
    def test_requires_api_key(self):
        message = EmailMultiAlternatives(
            subject='Test',
            body='Test',
            from_email='MediRecord <invites@example.com>',
            to=['staff@example.com'],
        )

        with self.assertRaisesMessage(ImproperlyConfigured, 'RESEND_API_KEY'):
            ResendEmailBackend().send_messages([message])

    def test_provider_http_error_is_sanitized(self):
        message = EmailMultiAlternatives(
            subject='Test',
            body='Sensitive activation link',
            from_email='MediRecord <invites@example.com>',
            to=['staff@example.com'],
        )
        provider_response = b'private provider response with recipient details'
        failure = HTTPError(
            'https://api.resend.com/emails',
            422,
            'Unprocessable Entity',
            None,
            io.BytesIO(provider_response),
        )

        with patch('core.email_backend.urlopen', side_effect=failure):
            with self.assertRaisesRegex(EmailDeliveryError, 'HTTP 422') as raised:
                ResendEmailBackend().send_messages([message])

        self.assertNotIn('private provider response', str(raised.exception))
        self.assertNotIn('Sensitive activation link', str(raised.exception))

    def test_connection_error_does_not_expose_provider_details(self):
        message = EmailMultiAlternatives(
            subject='Test',
            body='Test',
            from_email='MediRecord <invites@example.com>',
            to=['staff@example.com'],
        )

        with patch('core.email_backend.urlopen', side_effect=URLError('private network detail')):
            with self.assertRaisesRegex(EmailDeliveryError, 'Could not connect') as raised:
                ResendEmailBackend().send_messages([message])

        self.assertNotIn('private network detail', str(raised.exception))
