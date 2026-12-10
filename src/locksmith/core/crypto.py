# -*- encoding: utf-8 -*-
"""
locksmith.core.crypto module

This module contains cryptographic utility functions.
"""
import base64

import pysodium
from keri.core import coring, signing


def stretch_password_to_passcode(password: str, salt: bytes) -> str:
    """
    Stretch a user password of any length into a 22-character passcode
    suitable for KERI's Habery bran parameter.

    Uses Argon2id for memory-hard password hashing.

    Args:
        password: The user's password (any length).
        salt: The 16-byte Argon2id salt stored with this vault.

    Returns:
        A 22-character Base64-encoded passcode.
    """
    # Stretch using Argon2id
    stretched = pysodium.crypto_pwhash(
        outlen=16,
        passwd=password,
        salt=salt,
        opslimit=2,
        memlimit=67108864,  # 64 MB
        alg=pysodium.crypto_pwhash_ALG_ARGON2ID13,
    )

    # Encode to base64 (URL-safe, remove padding to get 22 chars)
    passcode_22 = base64.urlsafe_b64encode(stretched).decode().rstrip("=")

    return passcode_22


def bran_signer(bran, tier, *, temp=False):
    """Derive the same encryption identity as Keripy Habery.setup."""
    if len(bran) < 21:
        raise ValueError("Bran (passcode seed material) too short.")
    salter = signing.Salter(qb64=coring.MtrDex.Salt_128 + "A" + bran[:21])
    return salter.signer(transferable=False, tier=tier, temp=temp)
