# Gmail API email delivery

Production invitation and password-reset mail is sent through the Gmail API
over HTTPS (port 443). No custom sending domain or SMTP port is required. The
backend uses only the `gmail.send` OAuth scope and never logs OAuth credentials,
message bodies, recipients, or activation/reset links.

## Google setup

1. In Google Cloud Console, create a project and enable the Gmail API.
2. Configure the OAuth consent screen. Add the Gmail account that will send
   MediRecord mail as a test user while the app is in Testing status.
3. Add the scope `https://www.googleapis.com/auth/gmail.send`.
4. Create a Web application OAuth client and add this authorized redirect URI:
   `https://developers.google.com/oauthplayground`.
5. In Google's OAuth 2.0 Playground, open settings and enable **Use your own
   OAuth credentials**. Enter the OAuth client ID and secret, request only the
   `gmail.send` scope, authorize the same Gmail account that will be the sender,
   and exchange the authorization code for tokens. Copy the refresh token
   directly into the backend host's secret environment configuration.
6. Configure the backend environment:
   - `GMAIL_API_CLIENT_ID`
   - `GMAIL_API_CLIENT_SECRET`
   - `GMAIL_API_REFRESH_TOKEN`
   - `DJANGO_DEFAULT_FROM_EMAIL`, using the Gmail account authorized above
   - optionally `GMAIL_API_TIMEOUT_SECONDS` (default: 10)
7. Redeploy the backend and test an invitation to an address you control.

Never put these values in React, source control, or chat. Remove obsolete
`RESEND_API_KEY` and `DJANGO_EMAIL_*` settings from the host. The From address
must be the authorized Gmail mailbox or a Gmail **Send mail as** alias already
configured for that account.

## Google OAuth limitations

Google classifies `gmail.send` as a sensitive scope. Public production use may
require Google OAuth app verification. An External OAuth app left in Testing
has short-lived refresh-token behavior (typically seven days), so it is only a
development/test setup and may need reauthorization. Google may also display
an unverified-app warning during testing. Review Google's current verification
requirements before relying on this for a production hospital service.

Gmail sending quotas and anti-abuse limits still apply. The application cannot
send while the refresh token is expired/revoked or Google denies the scope.
Provider errors are returned as sanitized status/errors; response bodies and
tokens are not logged.

For local development with `DJANGO_DEBUG=True`, Django uses the console
backend and prints messages, including one-time links, to the local server
terminal. Use test accounts only and do not expose that terminal.
