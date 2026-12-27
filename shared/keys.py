import hashlib
import secrets


def new_key() -> str:
    return "tmt_" + secrets.token_urlsafe(32)


def hash_key(key: str) -> str:
    # A fast hash is safe because the key is 32 random bytes, unlike a password.
    return hashlib.sha256(key.encode()).hexdigest()
