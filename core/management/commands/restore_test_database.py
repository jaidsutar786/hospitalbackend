import os
import re
import subprocess
import tempfile
from pathlib import Path

from cryptography.exceptions import InvalidTag
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.management.base import BaseCommand, CommandError

from core.backup_crypto import decrypt_file, load_backup_key
from core.backup_files import (
    PrivateDocumentArchiveError,
    extract_private_document_archive,
    verify_private_document_archive,
)

BACKUP_NAME = re.compile(r'^medirecord_\d{8}T\d{6}Z_[0-9a-f]{32}\.pgdump\.enc$')
DOCUMENT_BACKUP_NAME = re.compile(r'^medirecord_\d{8}T\d{6}Z_[0-9a-f]{32}\.documents\.tar\.enc$')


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


def _target_environment(database):
    environment = os.environ.copy()
    environment['PGPASSWORD'] = database['PASSWORD']
    if database.get('OPTIONS', {}).get('sslmode'):
        environment['PGSSLMODE'] = str(database['OPTIONS']['sslmode'])
    return environment


class Command(BaseCommand):
    help = 'Restore a verified backup to the separately configured test database only.'

    def add_arguments(self, parser):
        parser.add_argument('--backup', required=True)
        parser.add_argument('--confirm-test-target', required=True)

    def handle(self, *args, **options):
        backup_directory = Path(settings.DATABASE_BACKUP_DIR).resolve()
        backup_path = Path(options['backup']).resolve()
        if (
            backup_path.parent != backup_directory
            or not BACKUP_NAME.fullmatch(backup_path.name)
            or not backup_path.is_file()
        ):
            raise CommandError('Choose an encrypted backup directly from the private backup directory.')
        documents_path = backup_directory / (
            backup_path.name.removesuffix('.pgdump.enc') + '.documents.tar.enc'
        )
        if (
            not DOCUMENT_BACKUP_NAME.fullmatch(documents_path.name)
            or not documents_path.is_file()
        ):
            raise CommandError('The matching encrypted private-document backup is missing.')

        target = settings.DATABASE_RESTORE_TEST_DATABASE
        target_name = target.get('NAME', '')
        if (
            not target_name.endswith('_restore_test')
            or options['confirm_test_target'] != target_name
            or not target.get('HOST')
            or not target.get('USER')
            or not target.get('PASSWORD')
        ):
            raise CommandError(
                'Configure a separate *_restore_test database and confirm its exact name.'
            )
        source = settings.DATABASES['default']
        if target_name == source.get('NAME'):
            raise CommandError('The configured restore target matches the application database.')
        document_target = Path(settings.PRIVATE_DOCUMENT_RESTORE_TEST_ROOT).resolve()
        document_source = Path(settings.PRIVATE_DOCUMENT_ROOT).resolve()
        if (
            not document_target.name.endswith('_restore_test')
            or document_target == document_source
            or document_target.is_relative_to(document_source)
            or document_source.is_relative_to(document_target)
            or document_target.exists()
        ):
            raise CommandError(
                'Configure a new, empty private-document directory ending in _restore_test.'
            )

        try:
            key = load_backup_key(settings.DATABASE_BACKUP_ENCRYPTION_KEY)
        except ImproperlyConfigured as error:
            raise CommandError(str(error)) from error

        descriptor, plaintext_name = tempfile.mkstemp(
            prefix='.restore-',
            suffix='.pgdump',
            dir=backup_directory,
        )
        os.close(descriptor)
        plaintext_path = Path(plaintext_name)
        document_descriptor, document_plaintext_name = tempfile.mkstemp(
            prefix='.documents-restore-',
            suffix='.tar',
            dir=backup_directory,
        )
        os.close(document_descriptor)
        document_plaintext_path = Path(document_plaintext_name)
        environment = _target_environment(target)
        try:
            try:
                decrypt_file(backup_path, plaintext_path, key)
                verify_private_document_archive(
                    documents_path,
                    key,
                    backup_directory,
                )
                decrypt_file(documents_path, document_plaintext_path, key)
            except InvalidTag as error:
                raise CommandError('Backup authentication failed; restore was stopped.') from error
            except PrivateDocumentArchiveError as error:
                raise CommandError('Private-document archive verification failed.') from error

            verification = subprocess.run(
                [
                    settings.DATABASE_BACKUP_PG_RESTORE,
                    '--list',
                    str(plaintext_path),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=environment,
                check=False,
            )
            if verification.returncode:
                raise CommandError('Backup archive verification failed; restore was stopped.')

            restore = subprocess.run(
                [
                    settings.DATABASE_BACKUP_PG_RESTORE,
                    '--clean',
                    '--if-exists',
                    '--exit-on-error',
                    '--no-owner',
                    '--no-privileges',
                    *_connection_arguments(target),
                    '--dbname',
                    target_name,
                    str(plaintext_path),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=environment,
                check=False,
            )
            if restore.returncode:
                raise CommandError('Test database restore failed; inspect sanitized server logs.')
            try:
                extract_private_document_archive(
                    document_plaintext_path,
                    document_target,
                )
            except PrivateDocumentArchiveError as error:
                raise CommandError(
                    'Private documents could not be restored to the isolated test directory.'
                ) from error
        except OSError as error:
            raise CommandError('PostgreSQL restore tools are unavailable or the restore failed.') from error
        finally:
            if plaintext_path.exists():
                plaintext_path.unlink()
            if document_plaintext_path.exists():
                document_plaintext_path.unlink()

        self.stdout.write(self.style.SUCCESS(
            f'Backup restored to the isolated test database {target_name}.'
        ))
