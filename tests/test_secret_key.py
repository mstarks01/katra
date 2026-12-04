"""The secret key and the encryption of a stored secret (ADRs 0150, 0153)."""

from __future__ import annotations

import hashlib
import logging

import pytest

from katra.config_files import SETTINGS_DIR_VAR
from katra.secret_key import (
    SECRET_KEY_FILE_VAR,
    SECRET_OLD_KEY_FILE_VAR,
    SecretKey,
    SecretKeyError,
    SecretUnreadable,
    decrypt,
    encrypt,
    encrypting_key,
    generate_key,
    key_id_of,
    key_not_made,
    load_keys,
)

KEY = SecretKey(bytes(range(32)))
OTHER = SecretKey(bytes(range(1, 33)))


def key_file(path, data: bytes = bytes(range(32)), mode: int = 0o600):
    path.write_bytes(data)
    path.chmod(mode)
    return path


class TestTheCiphertext:
    def test_it_starts_with_the_key_id_and_reads_back(self):
        sealed = encrypt(KEY, "KATRA_ANTHROPIC_API_KEY_FILE", "ciphertext", "sk-1")

        assert sealed[:8] == hashlib.sha256(bytes(range(32))).digest()[:8]
        assert key_id_of(sealed) == KEY.key_id
        assert decrypt(KEY, "KATRA_ANTHROPIC_API_KEY_FILE", "ciphertext", sealed) == (
            "sk-1"
        )

    def test_each_encryption_takes_a_new_96_bit_nonce(self):
        first = encrypt(KEY, "row", "field", "same")
        second = encrypt(KEY, "row", "field", "same")

        assert first[8:20] != second[8:20]
        assert first != second

    @pytest.mark.parametrize(
        ("row_id", "field"), [("other-row", "ciphertext"), ("row", "other_field")]
    )
    def test_a_copied_ciphertext_fails(self, row_id, field):
        sealed = encrypt(KEY, "row", "ciphertext", "sk-1")

        with pytest.raises(SecretUnreadable):
            decrypt(KEY, row_id, field, sealed)

    def test_a_changed_ciphertext_fails(self):
        sealed = bytearray(encrypt(KEY, "row", "field", "sk-1"))
        sealed[-1] ^= 1

        with pytest.raises(SecretUnreadable):
            decrypt(KEY, "row", "field", bytes(sealed))

    @pytest.mark.parametrize("kept", [8, 19, 20, 35])
    def test_a_cut_ciphertext_fails(self, kept):
        """A stored value cut inside its nonce or its tag fails as any other
        unreadable value, not as a fault of the service."""
        sealed = encrypt(KEY, "row", "field", "sk-1")[:kept]

        with pytest.raises(SecretUnreadable):
            decrypt(KEY, "row", "field", sealed)

    def test_another_key_fails(self):
        with pytest.raises(SecretUnreadable):
            decrypt(OTHER, "row", "field", encrypt(KEY, "row", "field", "sk-1"))

    def test_the_key_never_shows_in_its_repr(self):
        assert bytes(range(32)).hex() not in repr(KEY)


class TestTheKeyFiles:
    def test_the_named_file_is_the_current_key(self, tmp_path):
        path = key_file(tmp_path / "key")

        keys = load_keys({SECRET_KEY_FILE_VAR: str(path)})

        assert keys.current == KEY
        assert keys.old is None
        assert keys.generated is None

    def test_the_old_key_loads_beside_the_new_one(self, tmp_path):
        new = key_file(tmp_path / "new", bytes(range(1, 33)))
        old = key_file(tmp_path / "old")

        keys = load_keys(
            {SECRET_KEY_FILE_VAR: str(new), SECRET_OLD_KEY_FILE_VAR: str(old)}
        )

        assert (keys.current, keys.old) == (OTHER, KEY)
        assert keys.for_id(KEY.key_id) == KEY
        assert keys.for_id("0" * 16) is None

    @pytest.mark.parametrize("length", [0, 31, 33])
    def test_a_file_of_the_wrong_length_stops_the_start(self, tmp_path, length):
        path = key_file(tmp_path / "key", b"k" * length)

        with pytest.raises(SecretKeyError, match=f"{SECRET_KEY_FILE_VAR}.*32 bytes"):
            load_keys({SECRET_KEY_FILE_VAR: str(path)})

    def test_a_file_that_others_can_read_stops_the_start(self, tmp_path):
        path = key_file(tmp_path / "key", mode=0o604)

        with pytest.raises(SecretKeyError, match="other users read it"):
            load_keys({SECRET_KEY_FILE_VAR: str(path)})

    def test_a_missing_file_stops_the_start(self, tmp_path):
        with pytest.raises(SecretKeyError, match=SECRET_OLD_KEY_FILE_VAR):
            load_keys({SECRET_OLD_KEY_FILE_VAR: str(tmp_path / "none")})

    def test_the_key_itself_in_a_variable_is_refused(self):
        with pytest.raises(SecretKeyError, match="unset KATRA_SECRET_KEY"):
            load_keys({"KATRA_SECRET_KEY": "x" * 32})


class TestTheGeneratedKey:
    def test_with_no_setting_it_reads_secret_key_in_the_settings_directory(
        self, tmp_path
    ):
        key_file(tmp_path / "secret.key")

        keys = load_keys({SETTINGS_DIR_VAR: str(tmp_path)})

        assert keys.current == KEY
        assert keys.generated == tmp_path / "secret.key"

    def test_with_no_file_there_is_no_key(self, tmp_path):
        keys = load_keys({SETTINGS_DIR_VAR: str(tmp_path / "katra")})

        assert keys.current is None
        assert keys.generated == tmp_path / "katra" / "secret.key"

    def test_a_generated_key_is_32_private_bytes_and_its_path_is_logged(
        self, tmp_path, caplog
    ):
        path = tmp_path / "katra" / "secret.key"

        with caplog.at_level(logging.WARNING, logger="katra.secret_key"):
            key = generate_key(path)

        assert path.read_bytes() == key.material
        assert len(key.material) == 32
        assert path.stat().st_mode & 0o777 == 0o600
        assert str(path) in caplog.text
        assert "back" in caplog.text
        assert key.material.hex() not in caplog.text
        assert load_keys({SETTINGS_DIR_VAR: str(path.parent)}).current == key

    def test_a_generated_key_never_replaces_a_file(self, tmp_path):
        path = key_file(tmp_path / "secret.key")

        with pytest.raises(FileExistsError):
            generate_key(path)
        assert path.read_bytes() == bytes(range(32))


class TestTheEncryptingKey:
    """A process that loaded no key, beside a ``secret.key`` that a save made
    after the start (#2464, F7)."""

    def test_it_reads_the_file_and_never_replaces_it(self, tmp_path):
        keys = load_keys({SETTINGS_DIR_VAR: str(tmp_path)})
        key_file(tmp_path / "secret.key")

        assert encrypting_key(None, keys) == KEY
        assert (tmp_path / "secret.key").read_bytes() == bytes(range(32))

    def test_a_file_that_matches_the_stored_key_id_is_read(self, tmp_path):
        keys = load_keys({SETTINGS_DIR_VAR: str(tmp_path)})
        key_file(tmp_path / "secret.key")

        assert encrypting_key(KEY.key_id, keys) == KEY
        assert encrypting_key(OTHER.key_id, keys) is None

    def test_a_stored_key_id_and_no_file_make_no_key(self, tmp_path):
        keys = load_keys({SETTINGS_DIR_VAR: str(tmp_path)})

        assert encrypting_key(KEY.key_id, keys) is None
        assert not (tmp_path / "secret.key").exists()

    @pytest.mark.parametrize(
        ("data", "mode"), [(b"short", 0o600), (bytes(range(32)), 0o604)]
    )
    def test_a_file_that_fails_the_rules_raises(self, tmp_path, data, mode):
        keys = load_keys({SETTINGS_DIR_VAR: str(tmp_path)})
        key_file(tmp_path / "secret.key", data, mode)

        with pytest.raises(SecretKeyError):
            encrypting_key(None, keys)
        assert (tmp_path / "secret.key").read_bytes() == data


def test_a_key_failure_with_no_reason_names_the_error_and_no_path():
    """An ``OSError`` with no error number has no ``strerror``. The words then
    name the error type, and never the path of the file."""
    words = key_not_made(OSError(None, None, "/private/secret.key"))
    assert words == "The secret key could not be made: OSError"
