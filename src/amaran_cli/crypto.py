"""BLE Mesh security functions (Bluetooth Mesh Profile spec §3.6.5).

Ported from the verified implementation in wesbos/amaran-BLE-control
(src/mesh-controller.ts), backed by the `cryptography` library.
"""

from cryptography.hazmat.primitives.cmac import CMAC
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESCCM


def aes_ecb_block(key: bytes, data: bytes) -> bytes:
    """Encrypt a single 16-byte block with AES-128-ECB."""
    enc = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return enc.update(data) + enc.finalize()


def aes_cmac(key: bytes, message: bytes) -> bytes:
    c = CMAC(algorithms.AES(key))
    c.update(message)
    return c.finalize()


def s1(m: bytes) -> bytes:
    return aes_cmac(bytes(16), m)


def k2(net_key: bytes) -> tuple[int, bytes, bytes]:
    """Derive (NID, EncryptionKey, PrivacyKey) from a network key."""
    salt = s1(b"smk2")
    t = aes_cmac(salt, net_key)
    p = b"\x00"  # master security material
    t1 = aes_cmac(t, p + b"\x01")
    t2 = aes_cmac(t, t1 + p + b"\x02")
    t3 = aes_cmac(t, t2 + p + b"\x03")
    return t1[15] & 0x7F, t2, t3


def k4(app_key: bytes) -> int:
    """Derive the 6-bit application key AID."""
    salt = s1(b"smk4")
    t = aes_cmac(salt, app_key)
    return aes_cmac(t, b"id6\x01")[15] & 0x3F


def aes_ccm_encrypt(key: bytes, nonce: bytes, plaintext: bytes, mic_len: int = 4) -> bytes:
    return AESCCM(key, tag_length=mic_len).encrypt(nonce, plaintext, None)


def aes_ccm_decrypt(key: bytes, nonce: bytes, data: bytes, mic_len: int = 4) -> bytes:
    return AESCCM(key, tag_length=mic_len).decrypt(nonce, data, None)
