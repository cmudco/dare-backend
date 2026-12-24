"""AES-256-GCM encryption for secrets stored in the database, such as API keys."""

import base64
import hashlib
import os
from typing import List

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.conf import settings

NONCE_SIZE = 12


def _ciphers() -> List[AESGCM]:
    """The first encrypts; any of them may open a saved value.

    ``SECRET_KEY`` stays last, so values saved before ``ENCRYPTION_KEYS`` was set
    still open.
    """
    return [
        AESGCM(hashlib.sha256(key.encode()).digest())
        for key in (*settings.ENCRYPTION_KEYS, settings.SECRET_KEY)
    ]


def encrypt_value(plaintext: str) -> str:
    if not plaintext:
        return ""
    nonce = os.urandom(NONCE_SIZE)
    sealed = _ciphers()[0].encrypt(nonce, plaintext.encode(), None)
    return base64.b64encode(nonce + sealed).decode()


def decrypt_value(encrypted_text: str) -> str:
    """The saved text. Raises ``InvalidTag`` if it was changed or no key fits."""
    if not encrypted_text:
        return ""
    raw = base64.b64decode(encrypted_text)
    for cipher in _ciphers():
        try:
            return cipher.decrypt(raw[:NONCE_SIZE], raw[NONCE_SIZE:], None).decode()
        except InvalidTag:
            continue
    raise InvalidTag
