"""Tests for the crypto module: master key management and Fernet encryption."""

from __future__ import annotations

import base64
import codecs
import logging
import stat
from pathlib import Path

import pytest
from cryptography.fernet import Fernet, InvalidToken

from houndarr import crypto as crypto_module
from houndarr.crypto import MasterKeyError, decrypt, encrypt, ensure_master_key

# ---------------------------------------------------------------------------
# ensure_master_key
# ---------------------------------------------------------------------------


def test_ensure_master_key_creates_file(tmp_path: Path) -> None:
    """First call should create the key file."""
    key_path = tmp_path / "houndarr.masterkey"
    assert not key_path.exists()
    ensure_master_key(tmp_path)
    assert key_path.exists()


def test_ensure_master_key_returns_valid_fernet_key(tmp_path: Path) -> None:
    """Returned key must be a valid Fernet key (44-byte base64)."""
    key = ensure_master_key(tmp_path)
    # Fernet will raise ValueError if the key is invalid
    Fernet(key)


def test_ensure_master_key_idempotent(tmp_path: Path) -> None:
    """Second call must return the *same* key as the first."""
    key1 = ensure_master_key(tmp_path)
    key2 = ensure_master_key(tmp_path)
    assert key1 == key2


def test_ensure_master_key_file_permissions(tmp_path: Path) -> None:
    """Key file must be created with mode 0o600."""
    ensure_master_key(tmp_path)
    key_path = tmp_path / "houndarr.masterkey"
    mode = stat.S_IMODE(key_path.stat().st_mode)
    assert mode == 0o600


@pytest.mark.parametrize(
    "content",
    [b"", b"\n", b"not-a-fernet-key", Fernet.generate_key()[:-4]],
    ids=["empty", "blank-line", "garbage", "truncated"],
)
def test_ensure_master_key_refuses_a_damaged_key_file(tmp_path: Path, content: bytes) -> None:
    """A key file that holds no Fernet key is refused by name and left as it is."""
    key_path = tmp_path / "houndarr.masterkey"
    key_path.write_bytes(content)

    with pytest.raises(MasterKeyError) as excinfo:
        ensure_master_key(tmp_path)

    assert str(key_path) in str(excinfo.value)
    assert key_path.read_bytes() == content


def test_ensure_master_key_accepts_a_key_with_a_trailing_newline(tmp_path: Path) -> None:
    key = Fernet.generate_key()
    (tmp_path / "houndarr.masterkey").write_bytes(key + b"\n")

    assert ensure_master_key(tmp_path) == key


# Its base64 form holds both characters that differ between the two alphabets.
_KEY = base64.urlsafe_b64encode(b"\xfb\xff" * 16)


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(base64.b64encode(b"\xfb\xff" * 16), id="standard-alphabet"),
        pytest.param(codecs.BOM_UTF8 + _KEY, id="utf-8-bom"),
        pytest.param(_KEY.decode().encode("utf-16"), id="utf-16"),
        pytest.param(b'"' + _KEY + b'"', id="quoted"),
        pytest.param(_KEY + b"\x00", id="trailing-nul"),
        pytest.param(_KEY + b"=", id="extra-padding"),
    ],
)
def test_ensure_master_key_reads_a_key_file_saved_again_by_hand(
    tmp_path: Path, content: bytes
) -> None:
    """cryptography 50 read all of these, and 51 on its own refuses them."""
    key_path = tmp_path / "houndarr.masterkey"
    key_path.write_bytes(content)

    assert ensure_master_key(tmp_path) == _KEY
    assert key_path.read_bytes() == content


def test_ensure_master_key_removes_a_partly_written_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A write that fails leaves no key file behind to block the next start."""

    def failing_write(fd: int, data: bytes) -> int:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(crypto_module.os, "write", failing_write)

    with pytest.raises(OSError, match="No space left"):
        ensure_master_key(tmp_path)

    assert not (tmp_path / "houndarr.masterkey").exists()


def test_ensure_master_key_removes_a_short_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_write = crypto_module.os.write

    def short_write(fd: int, data: bytes) -> int:
        return real_write(fd, data[:10])

    monkeypatch.setattr(crypto_module.os, "write", short_write)

    with pytest.raises(OSError):
        ensure_master_key(tmp_path)

    assert not (tmp_path / "houndarr.masterkey").exists()


_GENERATED = "No master key file at {}; generated a new one"


def _crypto_messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "houndarr.crypto"]


def test_ensure_master_key_logs_a_generated_key_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="houndarr.crypto")

    ensure_master_key(tmp_path)
    ensure_master_key(tmp_path)

    assert _crypto_messages(caplog) == [_GENERATED.format(tmp_path / "houndarr.masterkey")]


def test_ensure_master_key_logs_nothing_for_an_existing_key(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "houndarr.masterkey").write_bytes(Fernet.generate_key())
    caplog.set_level(logging.INFO, logger="houndarr.crypto")

    ensure_master_key(tmp_path)

    assert _crypto_messages(caplog) == []


def test_ensure_master_key_logs_nothing_when_the_write_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def failing_write(fd: int, data: bytes) -> int:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(crypto_module.os, "write", failing_write)
    caplog.set_level(logging.INFO, logger="houndarr.crypto")

    with pytest.raises(OSError, match="No space left"):
        ensure_master_key(tmp_path)

    assert _crypto_messages(caplog) == []


def test_ensure_master_key_str_path(tmp_path: Path) -> None:
    """ensure_master_key must accept a plain str as well as a Path."""
    key = ensure_master_key(str(tmp_path))
    Fernet(key)


# ---------------------------------------------------------------------------
# encrypt / decrypt round-trip
# ---------------------------------------------------------------------------


def test_encrypt_decrypt_roundtrip() -> None:
    """Decrypting an encrypted value returns the original plaintext."""
    key = Fernet.generate_key()
    plaintext = "my-secret-api-key-1234"
    token = encrypt(plaintext, key)
    assert decrypt(token, key) == plaintext


def test_encrypt_returns_str() -> None:
    """encrypt() must return a str, not bytes."""
    key = Fernet.generate_key()
    result = encrypt("test", key)
    assert isinstance(result, str)


def test_decrypt_returns_str() -> None:
    """decrypt() must return a str, not bytes."""
    key = Fernet.generate_key()
    token = encrypt("test", key)
    result = decrypt(token, key)
    assert isinstance(result, str)


def test_encrypt_different_ciphertexts_for_same_input() -> None:
    """Two encrypt calls with the same input must produce different tokens (nonce)."""
    key = Fernet.generate_key()
    token1 = encrypt("same-value", key)
    token2 = encrypt("same-value", key)
    assert token1 != token2


def test_decrypt_wrong_key_raises_invalid_token() -> None:
    """Decrypting with a different key must raise InvalidToken."""
    key1 = Fernet.generate_key()
    key2 = Fernet.generate_key()
    token = encrypt("secret", key1)
    with pytest.raises(InvalidToken):
        decrypt(token, key2)


def test_decrypt_tampered_token_raises_invalid_token() -> None:
    """Decrypting a corrupted token must raise InvalidToken."""
    key = Fernet.generate_key()
    token = encrypt("secret", key)
    # Flip one character near the end of the token
    tampered = token[:-4] + ("XXXX" if not token.endswith("XXXX") else "YYYY")
    with pytest.raises(InvalidToken):
        decrypt(tampered, key)


# ---------------------------------------------------------------------------
# Integration: master key is loaded into app.state
# ---------------------------------------------------------------------------


def test_app_state_has_master_key(app: object) -> None:
    """After lifespan startup, app.state.master_key must be a valid Fernet key."""
    # `app` fixture is a TestClient; the underlying app is app.app
    from fastapi.testclient import TestClient

    assert isinstance(app, TestClient)
    master_key = app.app.state.master_key  # type: ignore[attr-defined]
    assert isinstance(master_key, bytes)
    Fernet(master_key)
