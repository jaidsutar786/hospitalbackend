# Private patient documents

Patient document endpoints require JWT authentication and the selected
`X-Hospital-ID`. Every read/upload is scoped to the active approved hospital.
Hospital Admins and Doctors may access documents; Receptionists are denied.
Doctors may upload/download only documents linked to their own assigned visit.
Hospital Admins may attach a document to a visit or upload it without one.

## API

- `POST /api/patients/{patient_id}/documents/` — multipart `file`, optional
  `visit_id`; returns metadata, never a URL or storage path.
- `GET /api/patients/{patient_id}/documents/` — lists authorized metadata.
- `GET /api/patient-documents/{document_id}/download/` — streams an authorized
  attachment with `private, no-store` and `nosniff` headers.

Only valid PDF, JPEG, and PNG file signatures are accepted; the size limit is
10 MB, and image dimensions are bounded. The client-provided MIME type is not
trusted. The original filename is sanitized for download display, while the
stored filename is randomly generated. Files use `PRIVATE_DOCUMENT_ROOT`, not
Django's public `MEDIA_ROOT`; the private storage backend deliberately has no
URL implementation. Successful upload and download actions are auditable.

Set `PRIVATE_DOCUMENT_ROOT` to a directory outside web/static roots and limit
its operating-system permissions to the Django service and authorized
operations account. Never place patient files under the frontend `public`
directory or publish `MEDIA_URL` links for this storage.
