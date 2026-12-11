"""nyx_vault - findings anyone in Nyx can add, only your fingerprint can read.

A locked mailbox with a slot: seal() needs only the public key, so background
work (radar watch, the future Kotlin bridge) can store findings without you.
open() needs the private key, which is kept wrapped by a key the phone's
security chip re-creates from your fingerprint (RSA signatures are
deterministic, so the same fingerprint gives the same key). The wrapping key
is never saved.

  seal: X25519 (fresh key per record) -> HKDF-SHA256 -> AES-256-GCM
  wrap: AES-256-GCM, key = SHA-256 of the chip's signature of a fixed phrase

  python nyx_vault.py setup      make the vault keys (once)
  python nyx_vault.py check      unlock once to prove it works

Needs python-cryptography (pkg). Without it, nothing is written in the clear:
sealing refuses (fail closed).
"""
import base64
import hashlib
import os
import secrets
import sys

LIB = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, LIB)
from nyx_approve import KEY_DIR, Refused, _run, _sign, touch  # noqa: E402

ALIAS = "nyx-vault"
PUB = os.path.join(KEY_DIR, "vault.pub")
PRIV = os.path.join(KEY_DIR, "vault.key.enc")
WINDOW = 5


def _lib():
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
        return hashes, serialization, X25519PrivateKey, X25519PublicKey, AESGCM, HKDF
    except ImportError:
        raise Refused("encryption library missing - run: pkg install python-cryptography")


def _wrap_key() -> bytes:
    """call within WINDOW seconds of a fingerprint"""
    return hashlib.sha256(b"nyx-vault-v1|" + _sign(ALIAS, "SHA256withRSA", b"nyx-vault-key-v1\n")).digest()


def _raw(key, serialization) -> bytes:
    return key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def _kdf(shared: bytes, salt: bytes) -> bytes:
    hashes, _, _, _, _, HKDF = _lib()
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=b"nyx-vault-seal-v1").derive(shared)


def ready() -> bool:
    return os.path.exists(PUB) and os.path.exists(PRIV)


def seal(data: bytes, aad: bytes) -> str:
    """encrypt for the vault owner; needs no fingerprint"""
    _, serialization, X25519PrivateKey, X25519PublicKey, AESGCM, _ = _lib()
    try:
        with open(PUB, "rb") as f:
            pub_raw = f.read()
    except OSError:
        raise Refused("no vault yet - run: nyx radar setup")
    eph = X25519PrivateKey.generate()
    eph_raw = _raw(eph.public_key(), serialization)
    key = _kdf(eph.exchange(X25519PublicKey.from_public_bytes(pub_raw)), eph_raw + pub_raw)
    nonce = secrets.token_bytes(12)
    return base64.b64encode(eph_raw + nonce + AESGCM(key).encrypt(nonce, data, aad)).decode()


class Opener:
    """holds the private key in memory only, for one session"""

    def __init__(self, priv):
        _, serialization, _, _, _, _ = _lib()
        self._priv = priv
        self._pub_raw = _raw(priv.public_key(), serialization)

    def open(self, blob: str, aad: bytes) -> bytes:
        _, _, _, X25519PublicKey, AESGCM, _ = _lib()
        b = base64.b64decode(blob)
        eph_raw, nonce, ct = b[:32], b[32:44], b[44:]
        key = _kdf(self._priv.exchange(X25519PublicKey.from_public_bytes(eph_raw)), eph_raw + self._pub_raw)
        return AESGCM(key).decrypt(nonce, ct, aad)


def unlock(why: str) -> Opener:
    """fingerprint -> chip re-creates the wrapping key -> private key in memory"""
    _, _, X25519PrivateKey, _, AESGCM, _ = _lib()
    if not ready():
        raise Refused("no vault yet - run: nyx radar setup")
    touch(why)
    with open(PRIV, "rb") as f:
        b = f.read()
    try:
        raw = AESGCM(_wrap_key()).decrypt(b[:12], b[12:], b"nyx-vault-v1")
    except Refused:
        raise
    except Exception:
        raise Refused("vault key did not open - wrong chip key, or the file was changed")
    return Opener(X25519PrivateKey.from_private_bytes(raw))


def setup() -> int:
    _, serialization, X25519PrivateKey, _, AESGCM, _ = _lib()
    if ready():
        print("  vault: already there")
        return 0
    os.makedirs(KEY_DIR, mode=0o700, exist_ok=True)
    _, out, _ = _run(["termux-keystore", "list"])
    if f'"{ALIAS}"'.encode() not in out:
        rc, _, err = _run(["termux-keystore", "generate", ALIAS, "-a", "RSA", "-s", "2048", "-u", str(WINDOW)])
        if rc != 0:
            raise Refused("chip key failed: " + err.decode(errors="replace")[:200])
        print(f"  chip key {ALIAS}: made (RSA, works {WINDOW} s after a fingerprint)")
    priv = X25519PrivateKey.generate()
    touch("Create the Nyx vault")
    nonce = secrets.token_bytes(12)
    raw = priv.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                             serialization.NoEncryption())
    blob = nonce + AESGCM(_wrap_key()).encrypt(nonce, raw, b"nyx-vault-v1")
    for path, data in ((PRIV, blob), (PUB, _raw(priv.public_key(), serialization))):
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
    print("  vault: made (findings can be added any time; reading needs your fingerprint)")
    return 0


def main(argv: list) -> int:
    try:
        if argv[:1] == ["setup"]:
            return setup()
        if argv[:1] == ["check"]:
            o = unlock("Check the Nyx vault")
            ok = o.open(seal(b"ok", b"check"), b"check") == b"ok"
            print("vault: unlocked and verified" if ok else "vault: FAILED")
            return 0 if ok else 1
    except Refused as e:
        print(f"nyx vault: {e}", file=sys.stderr)
        return 1
    print("usage: nyx_vault.py setup | check", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
