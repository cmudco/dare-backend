"""Move saved secrets from AES-CBC to AES-GCM, which detects a changed value."""

import base64
import hashlib
import os

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from django.conf import settings
from django.db import migrations

from core.services.encrypted_values import rewrite_encrypted_values
from core.utils.encryption import decrypt_value, encrypt_value


def _cbc(iv):
    key = hashlib.sha256(settings.SECRET_KEY.encode()).digest()
    return Cipher(algorithms.AES(key), modes.CBC(iv))


def _cbc_decrypt(stored):
    raw = base64.b64decode(stored)
    decryptor = _cbc(raw[:16]).decryptor()
    padded = decryptor.update(raw[16:]) + decryptor.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    return (unpadder.update(padded) + unpadder.finalize()).decode()


def _cbc_encrypt(text):
    iv = os.urandom(16)
    padder = padding.PKCS7(128).padder()
    encryptor = _cbc(iv).encryptor()
    padded = padder.update(text.encode()) + padder.finalize()
    return base64.b64encode(
        iv + encryptor.update(padded) + encryptor.finalize()
    ).decode()


def _rewrite(apps, convert):
    for place in rewrite_encrypted_values(apps, convert):
        print(f"  Left as it was, no key opens it: {place}")


def to_gcm(apps, schema_editor):
    _rewrite(apps, lambda stored: encrypt_value(_cbc_decrypt(stored)))


def to_cbc(apps, schema_editor):
    _rewrite(apps, lambda stored: _cbc_encrypt(decrypt_value(stored)))


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0005_platformsettings_embedding_model"),
        ("api_keys", "0003_alter_userproviderapikey_provider"),
        ("billing", "0030_backfill_user_wallet_preferences"),
        ("conversations", "0120_conversation_assessment"),
        ("mcp", "0013_alter_mcpserver_managers"),
        ("users", "0040_access_requests"),
    ]

    operations = [migrations.RunPython(to_gcm, to_cbc)]
