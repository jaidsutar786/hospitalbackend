import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.mail.backends.base import BaseEmailBackend


RESEND_EMAILS_URL = 'https://api.resend.com/emails'


class EmailDeliveryError(Exception):
    pass


class ResendEmailBackend(BaseEmailBackend):
    def send_messages(self, email_messages):
        messages = list(email_messages)
        if not messages:
            return 0
        if not settings.RESEND_API_KEY:
            raise ImproperlyConfigured('RESEND_API_KEY must be configured to send email.')

        sent = 0
        for message in messages:
            recipients = message.recipients()
            if not recipients:
                continue
            payload = self._payload(message, recipients)
            request = Request(
                RESEND_EMAILS_URL,
                data=json.dumps(payload).encode('utf-8'),
                headers={
                    'Authorization': f'Bearer {settings.RESEND_API_KEY}',
                    'Content-Type': 'application/json',
                },
                method='POST',
            )
            try:
                with urlopen(request, timeout=settings.RESEND_API_TIMEOUT_SECONDS) as response:
                    response.read()
                    if not 200 <= response.getcode() < 300:
                        raise EmailDeliveryError(
                            f'Email provider returned HTTP {response.getcode()}.'
                        )
            except HTTPError as error:
                error.close()
                if self.fail_silently:
                    continue
                raise EmailDeliveryError(
                    f'Email provider returned HTTP {error.code}.'
                ) from None
            except (URLError, TimeoutError, OSError):
                if self.fail_silently:
                    continue
                raise EmailDeliveryError('Could not connect to the email provider.') from None
            sent += 1
        return sent

    @staticmethod
    def _payload(message, recipients):
        sender = message.from_email or settings.DEFAULT_FROM_EMAIL
        if not sender or '@localhost' in sender.lower():
            raise ImproperlyConfigured(
                'DJANGO_DEFAULT_FROM_EMAIL must use a sender address verified with Resend.'
            )
        if message.attachments:
            raise EmailDeliveryError('Resend email delivery does not support attachments.')

        payload = {
            'from': sender,
            'to': recipients,
            'subject': message.subject,
        }
        if message.content_subtype == 'html':
            payload['html'] = message.body
        else:
            payload['text'] = message.body
        for content, mimetype in getattr(message, 'alternatives', ()):
            if mimetype == 'text/html':
                payload['html'] = content
        if message.cc:
            payload['cc'] = message.cc
        if message.bcc:
            payload['bcc'] = message.bcc
        if message.reply_to:
            payload['reply_to'] = message.reply_to
        return payload
