import base64
import io
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import patch

from cryptography.exceptions import InvalidTag
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from core.backup_crypto import decrypt_file, encrypt_stream, load_backup_key
from core.backup_files import (
    PrivateDocumentArchiveError,
    backup_private_documents,
    extract_private_document_archive,
    verify_private_document_archive,
)
from core.management.commands.backup_database import BackupFailure
from core.models import DatabaseBackupRun


class BackupCryptoTests(TestCase):
    def test_authenticated_encryption_round_trips_and_rejects_tampering(self):
        key = b'k' * 32
        encrypted = io.BytesIO()
        encrypt_stream(io.BytesIO(b'postgres archive bytes'), encrypted, key)

        with TemporaryDirectory() as directory:
            encrypted_path = Path(directory) / 'backup.enc'
            plaintext_path = Path(directory) / 'restored.dump'
            encrypted_path.write_bytes(encrypted.getvalue())
            decrypt_file(encrypted_path, plaintext_path, key)
            self.assertEqual(plaintext_path.read_bytes(), b'postgres archive bytes')

            damaged = bytearray(encrypted_path.read_bytes())
            damaged[20] ^= 0x01
            encrypted_path.write_bytes(damaged)
            with self.assertRaises(InvalidTag):
                decrypt_file(encrypted_path, plaintext_path, key)
            self.assertFalse(Path(f'{plaintext_path}.tmp').exists())

    def test_private_document_archive_round_trips_into_a_new_test_directory(self):
        key = b'd' * 32
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'private-documents'
            source_file = source / 'hospital' / 'patient' / 'scan.pdf'
            source_file.parent.mkdir(parents=True)
            source_file.write_bytes(b'%PDF-test')
            encrypted = root / 'documents.tar.enc'
            decrypted = root / 'documents.tar'
            target = root / 'restored_documents_restore_test'

            backup_private_documents(source, encrypted, key)
            verify_private_document_archive(encrypted, key, root)
            decrypt_file(encrypted, decrypted, key)
            extract_private_document_archive(decrypted, target)

            self.assertEqual(
                (target / 'hospital' / 'patient' / 'scan.pdf').read_bytes(),
                b'%PDF-test',
            )

    def test_document_archive_rejects_traversal_paths(self):
        import tarfile

        key = b'x' * 32
        with TemporaryDirectory() as directory:
            root = Path(directory)
            raw_archive = root / 'malicious.tar'
            with tarfile.open(raw_archive, 'w') as archive:
                info = tarfile.TarInfo('../outside.pdf')
                info.size = 4
                archive.addfile(info, io.BytesIO(b'data'))
            encrypted = root / 'malicious.tar.enc'
            with raw_archive.open('rb') as source, encrypted.open('wb') as destination:
                encrypt_stream(source, destination, key)

            with self.assertRaises(PrivateDocumentArchiveError):
                verify_private_document_archive(encrypted, key, root)

    def test_backup_key_requires_base64_encoded_32_bytes(self):
        encoded = base64.urlsafe_b64encode(b'a' * 32).decode()
        self.assertEqual(load_backup_key(encoded), b'a' * 32)
        with self.assertRaisesMessage(ImproperlyConfigured, '32-byte key'):
            load_backup_key('not-a-valid-key')


class BackupCommandTests(TestCase):
    def test_backup_records_success_and_skips_until_frequency_has_elapsed(self):
        key = base64.urlsafe_b64encode(b'z' * 32).decode()
        with TemporaryDirectory() as directory, override_settings(
            DATABASE_BACKUP_DIR=directory,
            DATABASE_BACKUP_ENCRYPTION_KEY=key,
        ):
            def create_encrypted_backup(path, database, environment, encryption_key):
                path.write_bytes(b'encrypted test fixture')

            def create_encrypted_document_archive(document_root, path, encryption_key):
                path.write_bytes(b'encrypted document fixture')

            with (
                patch('core.management.commands.backup_database._pg_dump', side_effect=create_encrypted_backup) as dump,
                patch('core.management.commands.backup_database._verify_archive') as verify,
                patch('core.management.commands.backup_database.backup_private_documents', side_effect=create_encrypted_document_archive) as backup_documents,
                patch('core.management.commands.backup_database.verify_private_document_archive') as verify_documents,
                patch('core.management.commands.backup_database._apply_retention') as retention,
            ):
                call_command('backup_database', force=True)
                run = DatabaseBackupRun.objects.get()
                self.assertEqual(run.status, DatabaseBackupRun.Status.SUCCEEDED)
                self.assertTrue((Path(directory) / run.file_name).is_file())
                self.assertTrue((Path(directory) / run.documents_file_name).is_file())
                self.assertGreater(run.bytes_written, 0)
                self.assertGreater(run.documents_bytes_written, 0)
                verify.assert_called_once()
                backup_documents.assert_called_once()
                verify_documents.assert_called_once()
                retention.assert_called_once()

                call_command('backup_database')
                dump.assert_called_once()

    def test_backup_records_sanitized_failure_code(self):
        key = base64.urlsafe_b64encode(b'y' * 32).decode()
        with TemporaryDirectory() as directory, override_settings(
            DATABASE_BACKUP_DIR=directory,
            DATABASE_BACKUP_ENCRYPTION_KEY=key,
        ):
            with patch(
                'core.management.commands.backup_database._pg_dump',
                side_effect=BackupFailure('pg_dump_failed'),
            ):
                with self.assertRaises(CommandError):
                    call_command('backup_database', force=True)

        run = DatabaseBackupRun.objects.get()
        self.assertEqual(run.status, DatabaseBackupRun.Status.FAILED)
        self.assertEqual(run.error_code, 'pg_dump_failed')
        self.assertNotIn('password', run.error_code.lower())

    def test_backup_key_configuration_failure_is_recorded(self):
        with TemporaryDirectory() as directory, override_settings(
            DATABASE_BACKUP_DIR=directory,
            DATABASE_BACKUP_ENCRYPTION_KEY='invalid',
        ):
            with self.assertRaises(CommandError):
                call_command('backup_database', force=True)

        run = DatabaseBackupRun.objects.get()
        self.assertEqual(run.status, DatabaseBackupRun.Status.FAILED)
        self.assertEqual(run.error_code, 'invalid_encryption_key')

    def test_restore_refuses_the_application_database_as_a_target(self):
        application_database = settings.DATABASES['default']['NAME']
        with TemporaryDirectory() as directory, override_settings(
            DATABASE_BACKUP_DIR=directory,
            DATABASE_RESTORE_TEST_DATABASE={
                'NAME': application_database,
                'HOST': 'localhost',
                'USER': 'test',
                'PASSWORD': 'test',
                'PORT': '5432',
            },
        ):
            backup = Path(directory) / (
                'medirecord_20261230T000000Z_'
                '00000000000000000000000000000000.pgdump.enc'
            )
            backup.write_bytes(b'placeholder')
            documents_backup = Path(directory) / (
                'medirecord_20261230T000000Z_'
                '00000000000000000000000000000000.documents.tar.enc'
            )
            documents_backup.write_bytes(b'placeholder')
            with self.assertRaises(CommandError):
                call_command(
                    'restore_test_database',
                    backup=str(backup),
                    confirm_test_target=application_database,
                )
