"""Ed25519 signing keys for access tokens, with older public keys kept for rotation."""

import hashlib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from app.core.config import get_settings


@dataclass(frozen=True)
class KeyRing:
    kid: str
    private: Ed25519PrivateKey
    public: dict[str, Ed25519PublicKey]


def _kid(pub: Ed25519PublicKey) -> str:
    raw = pub.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return hashlib.sha256(raw).hexdigest()[:16]


def _load_or_create_local(path: Path) -> bytes:
    if path.exists():
        return path.read_bytes()
    path.parent.mkdir(parents=True, exist_ok=True)
    pem = Ed25519PrivateKey.generate().private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    path.write_bytes(pem)
    path.chmod(0o600)
    return pem


@lru_cache
def key_ring() -> KeyRing:
    s = get_settings()
    if s.jwt_private_key_pem:
        pem = s.jwt_private_key_pem.encode()
    elif s.app_env == "test":
        pem = Ed25519PrivateKey.generate().private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    else:
        pem = _load_or_create_local(Path(s.jwt_key_file))
    private = serialization.load_pem_private_key(pem, password=None)
    if not isinstance(private, Ed25519PrivateKey):
        raise RuntimeError("JWT signing key must be Ed25519")
    current = private.public_key()
    public = {_kid(current): current}
    for old in s.jwt_previous_public_keys_pem:
        key = serialization.load_pem_public_key(old.encode())
        if isinstance(key, Ed25519PublicKey):
            public[_kid(key)] = key
    return KeyRing(kid=_kid(current), private=private, public=public)


def jwks() -> dict[str, list[dict[str, str]]]:
    import base64

    keys = []
    for kid, pub in key_ring().public.items():
        raw = pub.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        x = base64.urlsafe_b64encode(raw).decode().rstrip("=")
        keys.append(
            {"kty": "OKP", "crv": "Ed25519", "alg": "EdDSA", "use": "sig", "kid": kid, "x": x}
        )
    return {"keys": keys}
