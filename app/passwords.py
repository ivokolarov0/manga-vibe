"""Passwords, for the plugins that use them (library passwords, accounts): only a scrypt hash is stored,
and wrong guesses slow down.

    stored = hash_password("secret")      # "scrypt$n$r$p$salt$hash"
    check_password("secret", stored)       # True
    guard = Throttle()                    # one per kind of password
    guard.verify(key, password, stored)   # bool, or raises TooManyTries after MAX_TRIES wrong in a row
"""

import hashlib
import hmac
import secrets
import threading
import time
from collections.abc import Hashable

SCRYPT = (2**14, 8, 1)  # n, r, p: about 50 ms and 16 MB per try
MAX_TRIES = 5  # wrong passwords before each try has to wait (30 s, then doubling, up to 15 min)
FORGET = 24 * 3600  # seconds after which wrong tries don't count any more
MAX_KEYS = 5000  # names with wrong tries kept at most: anyone can make up new ones
# Tries run at most this many at once: a flood of logins (each with another name, so the per-name wait
# doesn't stop it) would otherwise take 16 MB on each of the web server's 40 threads, a lot on a small NAS
_slots = threading.BoundedSemaphore(2)


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int, dklen: int) -> bytes:
    with _slots:
        return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, dklen=dklen)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    n, r, p = SCRYPT
    digest = _scrypt(password, salt, n, r, p, 32)
    return f"scrypt${n}${r}${p}${salt.hex()}${digest.hex()}"


def check_password(password: str, stored: str | None) -> bool:
    try:
        kind, n, r, p, salt, digest = (stored or "").split("$")
        if kind != "scrypt":
            return False
        got = _scrypt(password, bytes.fromhex(salt), int(n), int(r), int(p), len(digest) // 2)
    except ValueError:
        return False
    return hmac.compare_digest(got.hex(), digest)


class TooManyTries(Exception):
    def __init__(self, seconds: int) -> None:
        super().__init__(f"Too many wrong passwords. Try again in {seconds} seconds.")
        self.seconds = seconds


class Throttle:
    """Counts wrong passwords per key (a library, an account name), in memory. After MAX_TRIES wrong ones
    in a row, each further try must wait (TooManyTries), so it can't be guessed quickly. The right one
    resets the count."""

    def __init__(self) -> None:
        self.fails: dict[Hashable, tuple[int, float]] = {}  # key -> (wrong tries in a row, no tries before this time)
        self._lock = threading.Lock()

    def verify(self, key: Hashable, password: str, stored: str | None) -> bool:
        with self._lock:
            count, until = self.fails.get(key, (0, 0.0))
            if until > time.time():
                raise TooManyTries(int(until - time.time()) + 1)
        ok = check_password(password or "", stored)
        with self._lock:
            if ok:
                self.fails.pop(key, None)
            else:
                count = self.fails.get(key, (0, 0.0))[0] + 1
                wait = min(30 * 2 ** (count - MAX_TRIES), 900) if count >= MAX_TRIES else 0
                self.fails[key] = (count, time.time() + wait)
                if len(self.fails) > MAX_KEYS:
                    self._forget()
        return ok

    def _forget(self) -> None:
        """Drop the old ones, then, while a tenth isn't free, the ones with the fewest wrong tries: made-up names
        have one each, so a flood of them doesn't clear the count of a name someone is guessing at."""
        old = time.time() - FORGET
        for key in [k for k, (_, until) in self.fails.items() if until < old]:
            del self.fails[key]
        spare = len(self.fails) - MAX_KEYS * 9 // 10
        if spare > 0:
            for key in sorted(self.fails, key=lambda k: self.fails[k])[:spare]:
                del self.fails[key]

    def clear(self) -> None:
        with self._lock:
            self.fails.clear()
