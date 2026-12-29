import hashlib
import secrets
from dataclasses import dataclass
from hmac import compare_digest
from typing import Self


@dataclass(frozen=True)
class PasswordHash:
    """An scrypt hash and its settings, written as scrypt:n:r:p:salt:key.

    Not the usual $ between the parts: Compose reads those in .env as variables.
    """

    n: int
    r: int
    p: int
    salt: bytes
    key: bytes

    @classmethod
    def create(cls, password: str, *, n: int = 2**15, r: int = 8, p: int = 3) -> Self:
        """The default settings are among those OWASP advises, and need 32 MB for each check."""
        salt = secrets.token_bytes(16)
        return cls(n, r, p, salt, _scrypt(password, salt, n, r, p))

    @classmethod
    def parse(cls, text: str) -> Self:
        """Raises ValueError for anything that str() of a PasswordHash cannot have produced."""
        name, n, r, p, salt, key = text.split(":")
        parsed = cls(int(n), int(r), int(p), bytes.fromhex(salt), bytes.fromhex(key))
        if name != "scrypt" or len(parsed.salt) != 16 or len(parsed.key) != 32:
            raise ValueError("Not a password hash")
        try:
            parsed.matches("")  # refuses impossible settings
        except (TypeError, OverflowError) as error:
            raise ValueError("Not a password hash") from error
        return parsed

    def __str__(self) -> str:
        return f"scrypt:{self.n}:{self.r}:{self.p}:{self.salt.hex()}:{self.key.hex()}"

    def fingerprint(self) -> bytes:
        """Differs between any two hashes, even of the same password."""
        return hashlib.sha256(str(self).encode()).digest()

    def matches(self, password: str) -> bool:
        return compare_digest(self.key, _scrypt(password, self.salt, self.n, self.r, self.p))


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    # A client can send half a surrogate pair. That is a wrong password, not an error.
    data = password.encode(errors="surrogatepass")
    # Python's own memory limit is just too low for the default settings.
    return hashlib.scrypt(data, salt=salt, n=n, r=r, p=p, maxmem=64 * 1024 * 1024, dklen=32)
