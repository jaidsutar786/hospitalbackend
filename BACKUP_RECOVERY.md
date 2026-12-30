# PostgreSQL backup and recovery

Backups use PostgreSQL's custom `pg_dump` format plus a streamed archive of the
private patient-document directory. Both artifacts use authenticated
AES-256-GCM encryption; the database archive is checked with
`pg_restore --list`, and the document archive is authenticated and validated
for safe paths and file types. Temporary plaintext archives live only in the
configured private backup directory and are removed after verification.

## Configure

1. Install matching PostgreSQL client tools (`pg_dump` and `pg_restore`) on the
   host that runs Django.
2. Set `DATABASE_BACKUP_DIR` and `PRIVATE_DOCUMENT_ROOT` to private absolute
   paths outside public/static directories.
3. Generate an independent 32-byte encryption key and put its base64 output in
   the deployment secret manager as `DATABASE_BACKUP_ENCRYPTION_KEY`:

   ```powershell
   python -c "import base64,secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"
   ```

   Do not commit the key, put it beside the backups, or print it in deployment
   logs. Keep a second protected key escrow so backups remain recoverable if
   the application host is lost.
4. Configure `DATABASE_BACKUP_FREQUENCY_HOURS` and
   `DATABASE_BACKUP_RETENTION_DAYS` as positive integers. The management
   command skips runs until the frequency has elapsed unless `--force` is used.
5. Apply migrations before enabling the scheduled task:

   ```powershell
   python backend\manage.py migrate
   ```

## Schedule on Windows

Run the following from an elevated PowerShell after replacing paths with the
deployment's actual Python and backend locations. Schedule it hourly; the
command itself enforces the configured frequency and retention.

```powershell
schtasks /Create /SC HOURLY /MO 1 /TN MediRecordPostgresBackup /ST 02:00 /F /TR '"C:\MediRecord\venv\Scripts\python.exe" "C:\MediRecord\backend\manage.py" backup_database'
```

Run `python manage.py backup_database --force` once as the scheduled-task
identity to verify its PostgreSQL tool access, environment variables, private
directory ACLs, encryption key, and network access. The Django admin
`Database backup runs` list records start/finish time, status, filename, size,
and a non-sensitive error code. Server logs intentionally suppress database
tool output.

Copy encrypted backups to a separate protected/off-site location using the
organization's approved transfer process. Retain the encryption key separately
from both the source database and backup copies.

## Test recovery only

Never restore a backup over the configured application database. Provision a
separate PostgreSQL test environment and a pre-created disposable database whose
name ends in `_restore_test`. Set `DATABASE_RESTORE_TEST_NAME`,
`DATABASE_RESTORE_TEST_USER`, `DATABASE_RESTORE_TEST_PASSWORD`,
`DATABASE_RESTORE_TEST_HOST`, and `DATABASE_RESTORE_TEST_PORT` to that target;
these settings must not point at the production database. The restore command
also rejects the configured application database, verifies the backup's
authenticated encryption and PostgreSQL archive structure, and requires the
operator to confirm the exact test database name. Set
`PRIVATE_DOCUMENT_RESTORE_TEST_ROOT` to a new, empty private directory ending
in `_restore_test`; document files are restored there, never to the configured
application document root.

```powershell
python backend\manage.py restore_test_database `
  --backup "C:\MediRecordPrivate\backups\medirecord_YYYYMMDDTHHMMSSZ_UUID.pgdump.enc" `
  --confirm-test-target medirecord_restore_test
```

This command can replace objects **only in that explicitly configured,
confirmed test database**. There is intentionally no dashboard restore button.

## Recovery verification

After a test restore:

1. Confirm the command completed successfully and the test database is
   reachable with the test-only credentials.
2. In a separate PowerShell session, point Django at the restored test database
   using its test-only connection values (do not reuse production credentials):

   ```powershell
   $env:DB_NAME = 'medirecord_restore_test'
   $env:DB_HOST = '<test-postgres-host>'
   $env:DB_USER = '<test-only-user>'
   $env:DB_PASSWORD = '<test-only-password>'
   python backend\manage.py check
   python backend\manage.py showmigrations
   ```

3. Confirm expected migrations are present, then run the Django tests against
   the restored test environment.
4. Verify
   representative hospital/patient/visit/prescription counts and tenant-scoped
   queries using authorized test accounts.
5. Verify the restored test environment cannot serve files or records to the
   production hostname. Keep test data access restricted and dispose of the
   environment using the organization's approved data-retention procedure.

The local encrypted `pg_dump`/`pg_restore` and private-document archive
round-trip was tested using a throwaway database and directory. Repeat the
recovery test in the actual separate deployment environment before relying on
this procedure.
