import base64
import os
import tempfile
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from django.core.exceptions import ImproperlyConfigured

MAGIC = b'MRDBK1'
NONCE_SIZE = 12
TAG_SIZE = 16
CHUNK_SIZE = 1024 * 1024


class AuthenticatedEncryptingWriter:
    def __init__(self, destination, key):
        self.destination = destination
        nonce = os.urandom(NONCE_SIZE)
        self.encryptor = Cipher(
            algorithms.AES(key),
            modes.GCM(nonce),
        ).encryptor()
        self.position = 0
        self.destination.write(MAGIC)
        self.destination.write(nonce)

    def write(self, data):
        self.destination.write(self.encryptor.update(data))
        self.position += len(data)
        return len(data)

    def tell(self):
        return self.position

    def flush(self):
        self.destination.flush()

    def finish(self):
        self.destination.write(self.encryptor.finalize())
        self.destination.write(self.encryptor.tag)
        self.destination.flush()


def load_backup_key(value):
    try:
        key = base64.b64decode(value, altchars=b'-_', validate=True)
    except (ValueError, TypeError) as error:
        raise ImproperlyConfigured(
            'DATABASE_BACKUP_ENCRYPTION_KEY must be a base64-encoded 32-byte key.'
        ) from error
    if len(key) != 32:
        raise ImproperlyConfigured(
            'DATABASE_BACKUP_ENCRYPTION_KEY must be a base64-encoded 32-byte key.'
        )
    return key


def encrypt_stream(source, destination, key):
    writer = AuthenticatedEncryptingWriter(destination, key)
    while True:
        chunk = source.read(CHUNK_SIZE)
        if not chunk:
            break
        writer.write(chunk)
    writer.finish()


def decrypt_file(source_path, destination_path, key):
    source_path = Path(source_path)
    destination_path = Path(destination_path)
    temporary_path = None
    try:
        with source_path.open('rb') as source:
            source.seek(0, os.SEEK_END)
            source_size = source.tell()
            minimum_size = len(MAGIC) + NONCE_SIZE + TAG_SIZE
            if source_size < minimum_size:
                raise InvalidTag
            source.seek(0)
            header = source.read(len(MAGIC) + NONCE_SIZE)
            if not header.startswith(MAGIC):
                raise InvalidTag
            nonce = header[len(MAGIC):]
            source.seek(-TAG_SIZE, os.SEEK_END)
            tag = source.read(TAG_SIZE)
            source.seek(len(header))

            descriptor, temporary_name = tempfile.mkstemp(
                prefix=f'.{destination_path.name}.',
                suffix='.tmp',
                dir=destination_path.parent,
            )
            temporary_path = Path(temporary_name)
            os.chmod(temporary_path, 0o600)
            decryptor = Cipher(
                algorithms.AES(key),
                modes.GCM(nonce, tag),
            ).decryptor()
            remaining = source_size - len(header) - TAG_SIZE
            with os.fdopen(descriptor, 'wb') as destination:
                while remaining:
                    chunk = source.read(min(CHUNK_SIZE, remaining))
                    if not chunk:
                        raise InvalidTag
                    remaining -= len(chunk)
                    destination.write(decryptor.update(chunk))
                destination.write(decryptor.finalize())
        os.replace(temporary_path, destination_path)
        temporary_path = None
        os.chmod(destination_path, 0o600)
    finally:
        if temporary_path and temporary_path.exists():
            temporary_path.unlink()
