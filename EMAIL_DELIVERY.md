# Email delivery with Resend

Production email uses Resend's HTTPS API rather than direct SMTP. The backend
sends API requests to `https://api.resend.com/emails` over HTTPS (port 443), so
it does not depend on outbound SMTP ports that are blocked on Render Free web
services. Django's invitation and password-reset messages use this backend.

## Configure Resend

1. Create a Resend account and verify a domain you control. A Netlify-hosted
   subdomain is not a domain you can verify; use your own domain and add the
   DNS records Resend provides.
2. Create an API key in Resend. Store it only as `RESEND_API_KEY` in the
   backend host's secret environment configuration. Never put it in React,
   commit it, or paste it into chat.
3. Configure `DJANGO_DEFAULT_FROM_EMAIL` with a sender on that verified domain,
   for example `MediRecord <invites@your-domain.example>`.
4. Optionally set `RESEND_API_TIMEOUT_SECONDS` (default: 10).
5. Redeploy the backend. Remove obsolete `DJANGO_EMAIL_HOST`,
   `DJANGO_EMAIL_PORT`, `DJANGO_EMAIL_HOST_USER`, `DJANGO_EMAIL_HOST_PASSWORD`,
   and `DJANGO_EMAIL_USE_TLS` variables from the host.

The API key is required when sending. The sender must be verified by Resend;
the application does not silently fall back to SMTP or the console in
production. Provider response bodies, API keys, recipient addresses, and
message contents are not logged by the custom backend.

For local development, Django uses the console email backend when
`DJANGO_DEBUG=True`. It prints email bodies and activation links to the local
server terminal, so use only test accounts and do not expose that terminal.

If a send fails, the backend raises a sanitized delivery error and the
invitation transaction is rolled back. Check the email provider dashboard and
backend logs for the HTTP status; do not enable Django `DEBUG` in production.
