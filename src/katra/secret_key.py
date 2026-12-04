"""The secret key, and the encryption of each secret that the job store holds
(ADRs 0150, 0153).

The store holds each vendor key and each client secret as a ciphertext under
a key that the database does not hold. ``KATRA_SECRET_KEY_FILE`` names the
key: a file of 32 random bytes under the rules of a secret file. With no
setting, the key is ``secret.key`` in the settings directory, which
:func:`generate_key` makes at the first ciphertext.

A ciphertext is the key ID (the first 8 bytes of the SHA-256 of the key), a
new random 96-bit nonce and the AES-256-GCM output. The associated data is
the row ID and the field name, so a ciphertext that somebody copies to
another row or field fails its check. :func:`encrypt` and :func:`decrypt` are
the one writer and the one reader of that form.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from katra.config_files import (
    create_private,
    private_fd,
    read_secret_file,
    settings_dir,
)
from katra.errors import ConfigError

logger = logging.getLogger(__name__)

SECRET_KEY_FILE_VAR = "KATRA_SECRET_KEY_FILE"
SECRET_OLD_KEY_FILE_VAR = "KATRA_SECRET_OLD_KEY_FILE"
#: The name of the key that the service makes in the settings directory.
GENERATED_KEY_NAME = "secret.key"
KEY_BYTES = 32
KEY_ID_BYTES = 8
NONCE_BYTES = 12
#: The length of the GCM tag at the end of a ciphertext.
TAG_BYTES = 16
#: The field name of a setting's ciphertext, in its associated data.
CIPHERTEXT_FIELD = "ciphertext"
#: The field name of a source's client secret, in its associated data.
CLIENT_SECRET_FIELD = "client_secret"


class SecretKeyError(ConfigError):
    """A secret key file that the service cannot use, or a key that does not
    match the key ID that the store holds. The message never holds a key."""


class SecretUnreadable(ValueError):
    """A ciphertext that the key does not decrypt: another key's, a copy from
    another row or field, or a changed one."""


@dataclass(frozen=True)
class SecretKey:
    """32 bytes of key. ``material`` is out of the repr."""

    material: bytes = field(repr=False)

    @property
    def key_id(self) -> str:
        """The first 8 bytes of the SHA-256 of the key, in hexadecimal."""
        return hashlib.sha256(self.material).digest()[:KEY_ID_BYTES].hex()


@dataclass(frozen=True)
class LoadedKeys:
    """The keys of one start: the current key, the key that
    ``KATRA_SECRET_OLD_KEY_FILE`` names for a key change, and the path of
    ``secret.key`` where no setting names the current key."""

    current: SecretKey | None
    old: SecretKey | None
    #: Where :func:`generate_key` makes the key. ``None`` where
    #: ``KATRA_SECRET_KEY_FILE`` names the key, because the service then
    #: never makes one.
    generated: Path | None

    def for_id(self, key_id: str) -> SecretKey | None:
        """The loaded key whose ID is ``key_id``, or ``None``."""
        return next(
            (
                key
                for key in (self.current, self.old)
                if key is not None and key.key_id == key_id
            ),
            None,
        )


def _associated(row_id: str, field_name: str) -> bytes:
    return json.dumps([row_id, field_name]).encode()


def encrypt(key: SecretKey, row_id: str, field_name: str, plaintext: str) -> bytes:
    """The ciphertext of ``plaintext`` for the field ``field_name`` of the row
    ``row_id``, with a new random nonce."""
    nonce = os.urandom(NONCE_BYTES)
    sealed = AESGCM(key.material).encrypt(
        nonce, plaintext.encode(), _associated(row_id, field_name)
    )
    return bytes.fromhex(key.key_id) + nonce + sealed


def key_id_of(ciphertext: bytes) -> str:
    """The ID of the key that made ``ciphertext``."""
    return ciphertext[:KEY_ID_BYTES].hex()


def decrypt(key: SecretKey, row_id: str, field_name: str, ciphertext: bytes) -> str:
    """The plaintext of ``ciphertext``, or :class:`SecretUnreadable` where
    ``key`` did not make it for this row and field, or it changed."""
    if len(ciphertext) < KEY_ID_BYTES + NONCE_BYTES + TAG_BYTES:
        raise SecretUnreadable("the ciphertext is too short")
    if key_id_of(ciphertext) != key.key_id:
        raise SecretUnreadable("another key made the ciphertext")
    nonce = ciphertext[KEY_ID_BYTES : KEY_ID_BYTES + NONCE_BYTES]
    try:
        plaintext = AESGCM(key.material).decrypt(
            nonce,
            ciphertext[KEY_ID_BYTES + NONCE_BYTES :],
            _associated(row_id, field_name),
        )
    except InvalidTag:
        raise SecretUnreadable("the ciphertext fails its check") from None
    return plaintext.decode()


def stored_secrets(
    ciphertexts: Mapping[str, bytes], keys: LoadedKeys
) -> dict[str, str]:
    """The plain text of each setting's ciphertext, by its variable.

    It raises :class:`SecretKeyError`, which empties the cell, where no
    loaded key made a ciphertext, and where a ciphertext fails its check.
    The message names the variable and the remedy, never a value.
    """
    plain = {}
    for var, sealed in ciphertexts.items():
        key = keys.for_id(key_id_of(sealed))
        if key is None:
            raise SecretKeyError(
                "no loaded secret key matches the key ID that the job store"
                f" holds: set {SECRET_KEY_FILE_VAR} to the key of this install on"
                " each instance, or reset the lost secrets on the Settings page"
            )
        try:
            plain[var] = decrypt(key, var, CIPHERTEXT_FIELD, sealed)
        except SecretUnreadable:
            raise SecretKeyError(
                f"the stored value of {var} fails its check: save it again"
            ) from None
    return plain


def _key(data: bytes, where: str) -> SecretKey:
    if len(data) != KEY_BYTES:
        raise SecretKeyError(f"{where} must hold {KEY_BYTES} bytes")
    return SecretKey(data)


def _key_from_file(env: Mapping[str, str], var: str) -> SecretKey | None:
    data = read_secret_file(env, var, SecretKeyError)
    return None if data is None else _key(data, f"the file that {var} names")


def load_keys(env: Mapping[str, str]) -> LoadedKeys:
    """The keys that ``env`` gives, or :class:`SecretKeyError`, which stops
    the start.

    ``KATRA_SECRET_KEY_FILE`` and ``KATRA_SECRET_OLD_KEY_FILE`` each name a
    file that :func:`~katra.config_files.read_secret_file` reads. With no
    ``KATRA_SECRET_KEY_FILE``, the current key is ``secret.key`` in the
    settings directory where it exists.
    """
    old = _key_from_file(env, SECRET_OLD_KEY_FILE_VAR)
    current = _key_from_file(env, SECRET_KEY_FILE_VAR)
    if current is not None:
        return LoadedKeys(current, old, None)
    path = settings_dir(env) / GENERATED_KEY_NAME
    if not path.exists():
        return LoadedKeys(None, old, path)
    return LoadedKeys(_read_generated(path), old, path)


def _read_generated(path: Path) -> SecretKey:
    """The key in ``secret.key`` at ``path``, under the rules of the file that
    ``KATRA_SECRET_KEY_FILE`` names, or :class:`SecretKeyError`."""
    with private_fd(path.parent, SecretKeyError):
        pass
    data = read_secret_file(
        {SECRET_KEY_FILE_VAR: str(path)}, SECRET_KEY_FILE_VAR, SecretKeyError
    )
    return _key(data or b"", str(path))


def generate_key(path: Path) -> SecretKey:
    """Make a new key of 32 random bytes at ``path`` by
    :func:`~katra.config_files.create_private`, and log the path. A file at
    ``path`` raises :class:`FileExistsError`."""
    key = SecretKey(os.urandom(KEY_BYTES))
    create_private(path, key.material)
    logger.warning(
        "made the secret key %s: back it up, because each stored vendor key"
        " and client secret needs it, or set %s",
        path,
        SECRET_KEY_FILE_VAR,
    )
    return key


def key_not_made(error: OSError) -> str:
    """What a page says where a new secret key could not be written: the one
    wording of that failure, with the reason of the operating system, or the
    name of the error where it gives no reason. The path of the file stays in
    the log line."""
    reason = error.strerror or type(error).__name__
    return f"The secret key could not be made: {reason}"


def encrypting_key(stored_key_id: str | None, keys: LoadedKeys) -> SecretKey | None:
    """The key that encrypts a new secret, or ``None`` where neither the
    loaded key nor ``secret.key`` matches ``stored_key_id``, the key ID that
    the store holds. The save of a vendor key and the save of a client
    secret both read it.

    Where the process loaded no key, :func:`_read_or_make_generated` gives
    the key of ``secret.key``. A file that fails the rules of
    :func:`load_keys` raises :class:`SecretKeyError`.
    """
    current = keys.current
    if current is None and keys.generated is not None:
        current = _read_or_make_generated(stored_key_id, keys.generated)
    if current is None or stored_key_id not in (None, current.key_id):
        return None
    return current


def _read_or_make_generated(stored_key_id: str | None, path: Path) -> SecretKey | None:
    """The key of ``secret.key`` at ``path``, for a process that loaded no key.

    With no stored key ID, it makes the file (:func:`generate_key`). Where
    the file exists, it reads the file under the rules of :func:`load_keys`
    and never replaces it: a save whose transaction failed, or another
    instance, made it. The file appears with all 32 bytes or not at all
    (:func:`~katra.file_writes.create_file`). With a stored key ID and no
    file, it gives ``None``.
    """
    if stored_key_id is None:
        try:
            return generate_key(path)
        except FileExistsError:
            pass
    elif not path.exists():
        return None
    return _read_generated(path)
