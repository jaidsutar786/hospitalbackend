import base64
import json
from email.message import EmailMessage as MimeEmailMessage
from email.policy import SMTP
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.mail.backends.base import BaseEmailBackend


GOOGLE_TOKEN_URL = 'https://oauth2.googleapis.com/token'
GMAIL_SEND_URL = 'https://gmail.googleapis.com/gmail/v1/users/me/messages/send'


class EmailDeliveryError(Exception):
    pass


class GmailApiEmailBackend(BaseEmailBackend):
    def send_messages(self, email_messages):
        messages = [message for message in email_messages if message.recipients()]
        if not messages:
            return 0
        self._validate_configuration()
        access_token = self._get_access_token()

        sent = 0
        for message in messages:
            request = Request(
                GMAIL_SEND_URL,
                data=json.dumps({'raw': self._raw_message(message)}).encode('utf-8'),
                headers={
                    'Authorization': f'Bearer {access_token}',
                    'Content-Type': 'application/json',
                },
                method='POST',
            )
            try:
                self._request_json(request, 'Gmail API')
            except EmailDeliveryError:
                if self.fail_silently:
                    continue
                raise
            sent += 1
        return sent

    @staticmethod
    def _validate_configuration():
        required = (
            ('GMAIL_API_CLIENT_ID', settings.GMAIL_API_CLIENT_ID),
            ('GMAIL_API_CLIENT_SECRET', settings.GMAIL_API_CLIENT_SECRET),
            ('GMAIL_API_REFRESH_TOKEN', settings.GMAIL_API_REFRESH_TOKEN),
        )
        missing = [name for name, value in required if not value]
        if missing:
            raise ImproperlyConfigured(
                f'Configure the Gmail API environment variables: {", ".join(missing)}.'
            )
        if not settings.DEFAULT_FROM_EMAIL or '@localhost' in settings.DEFAULT_FROM_EMAIL.lower():
            raise ImproperlyConfigured(
                'DJANGO_DEFAULT_FROM_EMAIL must match the Gmail account authorized for sending.'
            )

    def _get_access_token(self):
        body = urlencode({
            'client_id': settings.GMAIL_API_CLIENT_ID,
            'client_secret': settings.GMAIL_API_CLIENT_SECRET,
            'refresh_token': settings.GMAIL_API_REFRESH_TOKEN,
            'grant_type': 'refresh_token',
        }).encode('ascii')
        request = Request(
            GOOGLE_TOKEN_URL,
            data=body,
            headers={'Content-Type': 'application/x-www-form-urlencoded'},
            method='POST',
        )
        response = self._request_json(request, 'Google OAuth')
        access_token = response.get('access_token')
        if not isinstance(access_token, str) or not access_token:
            raise EmailDeliveryError('Google OAuth did not return an access token.')
        return access_token

    @staticmethod
    def _raw_message(message):
        sender = message.from_email or settings.DEFAULT_FROM_EMAIL
        mime_message = MimeEmailMessage(policy=SMTP)
        mime_message['From'] = sender
        mime_message['To'] = ', '.join(message.to)
        if message.cc:
            mime_message['Cc'] = ', '.join(message.cc)
        if message.bcc:
            mime_message['Bcc'] = ', '.join(message.bcc)
        if message.reply_to:
            mime_message['Reply-To'] = ', '.join(message.reply_to)
        mime_message['Subject'] = message.subject

        if message.content_subtype == 'html':
            mime_message.set_content(message.body, subtype='html', charset='utf-8')
        else:
            mime_message.set_content(message.body, charset='utf-8')
            for content, mimetype in getattr(message, 'alternatives', ()):
                if mimetype == 'text/html':
                    mime_message.add_alternative(content, subtype='html', charset='utf-8')

        for attachment in message.attachments:
            if isinstance(attachment, tuple):
                filename, content, *content_type = attachment
                mimetype = content_type[0] if content_type else None
            else:
                filename = attachment.filename
                content = attachment.content
                mimetype = attachment.mimetype
            if not isinstance(content, (str, bytes)):
                raise EmailDeliveryError('Unsupported Gmail API email attachment.')
            if isinstance(content, str):
                content = content.encode('utf-8')
            maintype, separator, subtype = (mimetype or 'application/octet-stream').partition('/')
            if not separator:
                maintype, subtype = 'application', 'octet-stream'
            mime_message.add_attachment(
                content,
                maintype=maintype,
                subtype=subtype,
                filename=filename,
            )

        encoded = base64.urlsafe_b64encode(mime_message.as_bytes()).decode('ascii')
        return encoded.rstrip('=')

    @staticmethod
    def _request_json(request, service_name):
        try:
            with urlopen(request, timeout=settings.GMAIL_API_TIMEOUT_SECONDS) as response:
                status_code = response.getcode()
                body = response.read()
                if not 200 <= status_code < 300:
                    raise EmailDeliveryError(
                        f'{service_name} returned HTTP {status_code}.'
                    )
        except HTTPError as error:
            status_code = error.code
            error.close()
            raise EmailDeliveryError(
                f'{service_name} returned HTTP {status_code}.'
            ) from None
        except (URLError, TimeoutError, OSError):
            raise EmailDeliveryError(
                f'Could not connect to {service_name}.'
            ) from None

        try:
            return json.loads(body.decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise EmailDeliveryError(
                f'{service_name} returned an invalid response.'
            ) from None
