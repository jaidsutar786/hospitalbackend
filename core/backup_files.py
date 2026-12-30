import os
import shutil
import tarfile
from pathlib import Path, PurePosixPath

from core.backup_crypto import AuthenticatedEncryptingWriter, decrypt_file


class PrivateDocumentArchiveError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _validate_member_name(name):
    member_path = PurePosixPath(name)
    if (
        not name
        or '\\' in name
        or member_path.is_absolute()
        or any(part in {'', '.', '..'} for part in member_path.parts)
    ):
        raise PrivateDocumentArchiveError('document_archive_path_invalid')
    return member_path


def backup_private_documents(document_root, encrypted_path, encryption_key):
    document_root = Path(document_root).resolve()
    encrypted_path = Path(encrypted_path)
    with encrypted_path.open('xb') as encrypted_output:
        os.chmod(encrypted_path, 0o600)
        writer = AuthenticatedEncryptingWriter(encrypted_output, encryption_key)
        with tarfile.open(fileobj=writer, mode='w|') as archive:
            if document_root.exists():
                for candidate in sorted(document_root.rglob('*')):
                    if candidate.is_symlink():
                        raise PrivateDocumentArchiveError('document_storage_symlink_found')
                    if candidate.is_file():
                        archive.add(
                            candidate,
                            arcname=candidate.relative_to(document_root).as_posix(),
                            recursive=False,
                        )
        writer.finish()


def verify_private_document_archive(encrypted_path, encryption_key, work_directory):
    plaintext_path = Path(work_directory) / f'.documents-verify-{os.urandom(16).hex()}.tar'
    try:
        decrypt_file(encrypted_path, plaintext_path, encryption_key)
        with tarfile.open(plaintext_path, mode='r:') as archive:
            for member in archive:
                _validate_member_name(member.name)
                if not (member.isfile() or member.isdir()):
                    raise PrivateDocumentArchiveError('document_archive_entry_invalid')
    except tarfile.TarError as error:
        raise PrivateDocumentArchiveError(
            'document_archive_verification_failed'
        ) from error
    finally:
        if plaintext_path.exists():
            plaintext_path.unlink()


def extract_private_document_archive(plaintext_path, target_root):
    target_root = Path(target_root).resolve()
    if target_root.exists():
        raise PrivateDocumentArchiveError('restore_document_target_must_be_new')
    staging_root = target_root.with_name(f'.{target_root.name}.restore-{os.urandom(8).hex()}')
    staging_root.mkdir(mode=0o700, parents=True)
    try:
        with tarfile.open(plaintext_path, mode='r:') as archive:
            members = archive.getmembers()
            validated = []
            for member in members:
                member_path = _validate_member_name(member.name)
                if not (member.isfile() or member.isdir()):
                    raise PrivateDocumentArchiveError('document_archive_entry_invalid')
                destination = staging_root.joinpath(*member_path.parts).resolve()
                if not destination.is_relative_to(staging_root.resolve()):
                    raise PrivateDocumentArchiveError('document_archive_path_invalid')
                validated.append((member, destination))

            for member, destination in validated:
                if member.isdir():
                    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
                    continue
                destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                source = archive.extractfile(member)
                if source is None:
                    raise PrivateDocumentArchiveError('document_archive_entry_invalid')
                with source, destination.open('xb') as output:
                    shutil.copyfileobj(source, output)
                os.chmod(destination, 0o600)
        os.chmod(staging_root, 0o700)
        os.replace(staging_root, target_root)
    except (OSError, tarfile.TarError):
        if staging_root.exists():
            shutil.rmtree(staging_root)
        raise
    except PrivateDocumentArchiveError:
        if staging_root.exists():
            shutil.rmtree(staging_root)
        raise
