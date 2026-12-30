"""Damage a volume's master key file, save it again as a person would, or count what it opens.

    docker run --rm -i -v VOLUME:/data --entrypoint python IMAGE - FORM < key-file.py

FORM is one of
    empty, text, blanks, cut     no key, no key, no key, and the first 20 bytes of one
    bom, quotes, standard, stray the same key with a byte-order mark and CRLF; in quotes; with +
                                 and / for - and _; with a line break and stray bytes inside
    read                         change nothing: open every stored API key as the image does
"standard" first gives the volume a key that holds both - and _, and encrypts the stored API
keys with it, since a key without them would be written back unchanged.
Works on a stopped volume and prints forms, counts and yes or no, never a key.
Exit: 0 done, 1 read found a key that doesn't open, 2 unknown form.
"""

import base64
import codecs
import os
import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from houndarr.crypto import decrypt, ensure_master_key

KEY = Path("/data/houndarr.masterkey")
DB = "/data/houndarr.db"
DAMAGED: dict[str, Callable[[bytes], bytes]] = {
    "empty": lambda key: b"",
    "text": lambda key: b"not a key",
    "blanks": lambda key: b"   \n",
    "cut": lambda key: key[:20],
}
SAVED_AGAIN: dict[str, Callable[[bytes], bytes]] = {
    "bom": lambda key: codecs.BOM_UTF8 + key + b"\r\n",
    "quotes": lambda key: b'"' + key + b'"\n',
    "standard": lambda key: base64.b64encode(base64.urlsafe_b64decode(key)),
    "stray": lambda key: key[:20] + b"\r\n" + key[20:] + b" \xa0\n",
}


def use_a_key_with_both_signs(key: bytes) -> bytes:
    """Encrypt the stored API keys with a key that holds both - and _, and return it."""
    old = Fernet(key)
    while not (b"-" in key and b"_" in key):
        key = Fernet.generate_key()
    new = Fernet(key)
    con = sqlite3.connect(DB)
    for number, token in con.execute("SELECT id, encrypted_api_key FROM instances").fetchall():
        fresh = new.encrypt(old.decrypt(token.encode())).decode()
        con.execute("UPDATE instances SET encrypted_api_key = ? WHERE id = ?", (fresh, number))
    con.commit()
    con.close()
    return key


def rewrite(form: str) -> None:
    key = KEY.read_bytes().strip()
    if form == "standard":
        key = use_a_key_with_both_signs(key)
    content = {**DAMAGED, **SAVED_AGAIN}[form](key)
    # In place, so the file keeps its owner and mode.
    fd = os.open(KEY, os.O_WRONLY | os.O_TRUNC)
    os.write(fd, content)
    os.close(fd)
    print(f"{form}: written, differs from the key: {'yes' if content != key else 'no'}")


def read() -> int:
    raw = KEY.read_bytes()
    try:
        Fernet(raw.strip())
        alone = "opens"
    except ValueError:
        alone = "refuses"
    key = ensure_master_key("/data")
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    tokens = [token for (token,) in con.execute("SELECT encrypted_api_key FROM instances")]
    good = 0
    for token in tokens:
        try:
            good += bool(decrypt(token, key))
        except InvalidToken:
            continue
    same = "unchanged" if KEY.read_bytes() == raw else "CHANGED"
    print(f"cryptography alone {alone} the file; {good} of {len(tokens)} keys open; file {same}")
    return 0 if tokens and good == len(tokens) else 1


def main() -> int:
    form = sys.argv[1] if len(sys.argv) == 2 else ""
    if form == "read":
        return read()
    if form not in {**DAMAGED, **SAVED_AGAIN}:
        print(__doc__, file=sys.stderr)
        return 2
    rewrite(form)
    return 0


if __name__ == "__main__":
    sys.exit(main())
