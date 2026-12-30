import logging
import os
import re
import subprocess
import tarfile
import tempfile
import uuid
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from cryptography.exceptions import InvalidTag

from core.backup_crypto import (
    decrypt_file,
    encrypt_stream,
    load_backup_key,
)
from core.backup_files import (
    PrivateDocumentArchiveError,
    backup_private_documents,
    verify_private_document_archive,
)
from core.models import DatabaseBackupRun

logger = logging.getLogger(__name__)
BACKUP_NAME = re.compile(r'^medirecord_\d{8}T\d{6}Z_[0-9a-f]{32}\.pgdump\.enc$')
DOCUMENT_BACKUP_NAME = re.compile(r'^medirecord_\d{8}T\d{6}Z_[0-9a-f]{32}\.documents\.tar\.enc$')


class BackupFailure(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _database_environment(database):
    environment = os.environ.copy()
    environment['PGPASSWORD'] = database.get('PASSWORD', '')
    options = database.get('OPTIONS', {})
    if options.get('sslmode'):
        environment['PGSSLMODE'] = str(options['sslmode'])
    return environment


def _connection_arguments(database):
    arguments = []
    for option, setting_name in (
        ('--host', 'HOST'),
        ('--port', 'PORT'),
        ('--username', 'USER'),
    ):
        value = database.get(setting_name)
        if value:
            arguments.extend((option, str(value)))
    return arguments


def _pg_dump(temporary_path, database, environment, key):
    arguments = [
        settings.DATABASE_BACKUP_PG_DUMP,
        '--format=custom',
        '--no-owner',
        '--no-privileges',
        '--no-password',
        *_connection_arguments(database),
        str(database['NAME']),
    ]
    with tempfile.TemporaryFile() as error_output:
        process = subprocess.Popen(
            arguments,
            stdout=subprocess.PIPE,
            stderr=error_output,
            env=environment,
        )
        try:
            with temporary_path.open('xb') as encrypted_output:
                os.chmod(temporary_path, 0o600)
                encrypt_stream(process.stdout, encrypted_output, key)
            process.stdout.close()
            return_code = process.wait()
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        if return_code:
            raise BackupFailure('pg_dump_failed')


def _verify_archive(encrypted_path, environment, key, work_directory):
    descriptor, plaintext_name = tempfile.mkstemp(
        prefix='.verify-',
        suffix='.pgdump',
        dir=work_directory,
    )
    os.close(descriptor)
    plaintext_path = Path(plaintext_name)
    try:
        decrypt_file(encrypted_path, plaintext_path, key)
        result = subprocess.run(
            [settings.DATABASE_BACKUP_PG_RESTORE, '--list', str(plaintext_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=environment,
            check=False,
        )
        if result.returncode:
            raise BackupFailure('archive_verification_failed')
    finally:
        if plaintext_path.exists():
            plaintext_path.unlink()


def _apply_retention(directory, retention_days):
    cutoff = timezone.now().timestamp() - timedelta(days=retention_days).total_seconds()
    for candidate in directory.iterdir():
        if not (
            BACKUP_NAME.fullmatch(candidate.name)
            or DOCUMENT_BACKUP_NAME.fullmatch(candidate.name)
        ) or not candidate.is_file():
            continue
        if candidate.stat().st_mtime < cutoff:
            candidate.unlink()


class Command(BaseCommand):
    help = 'Create and verify an encrypted PostgreSQL backup.'

    def add_arguments(self, parser):
        parser.add_argument('--force', action='store_true')

    def handle(self, *args, **options):
        backup_directory = Path(settings.DATABASE_BACKUP_DIR).resolve()
        frequency = settings.DATABASE_BACKUP_FREQUENCY_HOURS
        retention = settings.DATABASE_BACKUP_RETENTION_DAYS
        if frequency < 1 or retention < 1:
            raise CommandError('Backup frequency and retention must be positive.')

        if not options['force']:
            latest = DatabaseBackupRun.objects.filter(
                status=DatabaseBackupRun.Status.SUCCEEDED,
            ).order_by('-finished_at').first()
            if latest and latest.finished_at > timezone.now() - timedelta(hours=frequency):
                self.stdout.write('Backup skipped; the configured frequency has not elapsed.')
                return

        try:
            backup_directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(backup_directory, 0o700)
        except OSError as error:
            raise CommandError('The private backup directory is not available.') from error

        run = DatabaseBackupRun.objects.create(status=DatabaseBackupRun.Status.RUNNING)
        try:
            key = load_backup_key(settings.DATABASE_BACKUP_ENCRYPTION_KEY)
        except ImproperlyConfigured as error:
            run.status = DatabaseBackupRun.Status.FAILED
            run.error_code = 'invalid_encryption_key'
            run.finished_at = timezone.now()
            run.save(update_fields=('status', 'error_code', 'finished_at'))
            logger.error('Database backup configuration is invalid.')
            raise CommandError(str(error)) from error
        timestamp = timezone.now().strftime('%Y%m%dT%H%M%SZ')
        file_name = f'medirecord_{timestamp}_{uuid.uuid4().hex}.pgdump.enc'
        output_path = backup_directory / file_name
        partial_path = backup_directory / f'.{file_name}.partial'
        documents_file_name = file_name.removesuffix('.pgdump.enc') + '.documents.tar.enc'
        documents_output_path = backup_directory / documents_file_name
        documents_partial_path = backup_directory / f'.{documents_file_name}.partial'
        database = settings.DATABASES['default']
        environment = _database_environment(database)
        try:
            _pg_dump(partial_path, database, environment, key)
            backup_private_documents(
                settings.PRIVATE_DOCUMENT_ROOT,
                documents_partial_path,
                key,
            )
            _verify_archive(
                partial_path,
                environment,
                key,
                backup_directory,
            )
            verify_private_document_archive(
                documents_partial_path,
                key,
                backup_directory,
            )
            os.replace(partial_path, output_path)
            os.replace(documents_partial_path, documents_output_path)
            os.chmod(output_path, 0o600)
            os.chmod(documents_output_path, 0o600)
            run.status = DatabaseBackupRun.Status.SUCCEEDED
            run.file_name = file_name
            run.bytes_written = output_path.stat().st_size
            run.documents_file_name = documents_file_name
            run.documents_bytes_written = documents_output_path.stat().st_size
            try:
                _apply_retention(backup_directory, retention)
            except OSError:
                logger.error('Database backup retention cleanup failed.')
                self.stderr.write('Warning: backup retention cleanup failed.')
        except (BackupFailure, PrivateDocumentArchiveError) as error:
            for failed_path in (
                partial_path,
                output_path,
                documents_partial_path,
                documents_output_path,
            ):
                if failed_path.exists():
                    failed_path.unlink()
            run.status = DatabaseBackupRun.Status.FAILED
            run.error_code = error.code
            logger.error('Database backup failed with code=%s; command output was suppressed.', error.code)
            raise CommandError('Database backup failed; inspect the sanitized server log.')
        except (InvalidTag, OSError, ValueError, tarfile.TarError):
            for failed_path in (
                partial_path,
                output_path,
                documents_partial_path,
                documents_output_path,
            ):
                if failed_path.exists():
                    failed_path.unlink()
            run.status = DatabaseBackupRun.Status.FAILED
            run.error_code = 'backup_operation_failed'
            logger.error('Database backup failed; sensitive command output was suppressed.')
            raise CommandError('Database backup failed; inspect the sanitized server log.')
        finally:
            run.finished_at = timezone.now()
            run.save(update_fields=(
                'status',
                'finished_at',
                'file_name',
                'bytes_written',
                'documents_file_name',
                'documents_bytes_written',
                'error_code',
            ))

        self.stdout.write(self.style.SUCCESS(f'Backup verified: {file_name}'))
