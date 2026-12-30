"""Block 12, the door: who may sign in, and to which shop.

    with Logins(database) as door:
        token = door.sign_in("asha", password)     the browser keeps it, the database only its fingerprint
        person = door.who(token)                   their name, role and shop, or None

The shop always comes from the login, never from anything the browser says. `who` is asked again before every step on
the desk, so switching a login off, changing its password or taking the person off the staff list works at once.
"""

import hashlib
import hmac
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from threading import Semaphore

from marlo.people import INDIA, person
from marlo.records import NotFound, RecordsUnavailable, ShopRecords, store
from marlo.records.lookups import DATABASE

LASTS = timedelta(hours=12)   # then they sign in again
SHORTEST = 10                 # characters in a password
MOST_TRIES = 5                # wrong ones in a row
WAIT = timedelta(minutes=5)   # after that many

# OWASP's advice for scrypt. One hash takes about 32 MB of memory, so only a few run at once.
N, R, P = 2**15, 8, 3
_few = Semaphore(4)


class WrongLogin(Exception):
    """Says the same whatever was wrong, so that nobody can find out which usernames exist."""

    def __init__(self):
        super().__init__(f"This username and password do not go together. After {MOST_TRIES} wrong passwords, Marlo waits "
                         f"{WAIT.seconds // 60} minutes before it takes another.")


@dataclass(frozen=True)
class Login:
    username: str
    shop_id: str
    shop_name: str
    name: str
    role: str


@dataclass(frozen=True)
class Account:
    """For the list of logins."""
    username: str
    shop_id: str
    name: str
    active: bool


def _scrypt(password: str, salt: bytes) -> str:
    with _few:
        return hashlib.scrypt(password.encode(), salt=salt, n=N, r=R, p=P, maxmem=64 * 1024 * 1024).hex()


def hashed(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}${_scrypt(password, salt)}"


def fits(password: str, stored: str) -> bool:
    salt, _, wanted = stored.partition("$")
    return hmac.compare_digest(_scrypt(password, bytes.fromhex(salt)), wanted)


NOBODY = f"{'00' * 16}${'0' * 128}"  # no password gives this. For taking as long over a username that does not exist


def _fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _good(password: str, username: str) -> str:
    if len(password) < SHORTEST:
        raise ValueError(f"A password needs at least {SHORTEST} characters.")
    if len(password) > 200:
        raise ValueError("A password can have at most 200 characters.")
    if username in password.casefold():
        raise ValueError("The password must not contain the username.")
    return password


class Logins:
    def __init__(self, database: store.Where = DATABASE, now: Callable[[], datetime] = lambda: datetime.now(INDIA)):
        self.database, self._now = store.place(database), now
        try:
            self._db = store.connect(self.database, None, write=True, role=store.DOOR, timeout=15)
        except store.Errors as e:
            raise RecordsUnavailable(f"Cannot open {store.called(database)}: {e}") from e

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> "Logins":
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def _do(self, sql: str, **values) -> list[tuple]:
        try:
            return self._db.execute(sql, values).fetchall()
        except store.Errors as e:
            raise RecordsUnavailable(f"Logins cannot be used now: {e}") from e

    def needed(self) -> bool:
        """Whether someone has to sign in. Only the one shop of a file on this computer can do without, and only until
        it gets its first login."""
        if store.is_postgres(self.database):
            return True
        return bool(self._do("SELECT 1 FROM logins LIMIT 1")) or self._do("SELECT count(*) FROM shops")[0][0] != 1

    # Signing in

    def sign_in(self, username: str, password: str) -> str:
        """Returns the token of a new session."""
        username, now = (username or "").strip().casefold(), self._now()
        # The try is counted before the password is looked at, so many at the same time get no extra guesses.
        self._do("UPDATE logins SET tries = tries + 1 WHERE username = :user AND active = 1 "
                 "AND (wait_until IS NULL OR wait_until <= :now)", user=username, now=_text(now))
        rows = self._do("SELECT password_hash, tries, active, wait_until FROM logins WHERE username = :user", user=username)
        stored, tries, active, wait_until = rows[0] if rows else (NOBODY, 0, 0, None)
        waiting = wait_until is not None and wait_until > _text(now)
        may = bool(active) and not waiting and tries <= MOST_TRIES
        right = fits((password or "")[:1000], stored)
        if active and not waiting and tries >= MOST_TRIES and not (may and right):
            self._do("UPDATE logins SET tries = 0, wait_until = :until WHERE username = :user",
                     user=username, until=_text(now + WAIT))
        if not (may and right):
            raise WrongLogin()
        self._do("UPDATE logins SET tries = 0, wait_until = NULL WHERE username = :user", user=username)
        self._do("DELETE FROM sessions WHERE until <= :now", now=_text(now))
        token = secrets.token_urlsafe(32)
        self._do("INSERT INTO sessions (token_hash, username, until) VALUES (:token, :user, :until)",
                 token=_fingerprint(token), user=username, until=_text(now + LASTS))
        if self.who(token) is None:  # no longer on the shop's staff list
            self.sign_out(token)
            raise WrongLogin()
        return token

    def who(self, token: str | None) -> Login | None:
        """The person behind a token, as of now."""
        if not token:
            return None
        rows = self._do("SELECT username, shop_id, name FROM sessions JOIN logins USING (username) "
                        "WHERE token_hash = :token AND until > :now AND active = 1",
                        token=_fingerprint(token), now=_text(self._now()))
        if not rows:
            return None
        username, shop_id, name = rows[0]
        try:
            with ShopRecords(shop_id, self.database) as shop:
                role = next((p.role for p in shop.list_staff() if p.name == name), None)
                return role and Login(username, shop_id, shop.name(), name, role)
        except NotFound:
            return None

    def sign_out(self, token: str) -> None:
        self._do("DELETE FROM sessions WHERE token_hash = :token", token=_fingerprint(token))

    def change_password(self, username: str, old: str, new: str) -> None:
        """By the person themselves. Every place where they are signed in has to sign in again."""
        self.sign_out(self.sign_in(username, old))  # counts wrong ones like any other try
        self.set_password(username, new)

    # Looking after logins, from the command line only

    def add(self, username: str, shop_id: str, name: str, password: str) -> None:
        username, name = username.strip().casefold(), person(name)
        if not username or any(c.isspace() for c in username) or len(username) > 100:
            raise ValueError("A username has no spaces and at most 100 characters.")
        with ShopRecords(shop_id, self.database) as shop:
            staff = [p.name for p in shop.list_staff()]
        if name not in staff:
            raise ValueError(f"{name} is not in staff.csv of {shop_id}. It has: {', '.join(staff) or 'nobody'}.")
        if self._do("SELECT 1 FROM logins WHERE username = :user", user=username):
            raise ValueError(f"There is already a login called {username}.")
        self._do("INSERT INTO logins (username, shop_id, name, password_hash) VALUES (:user, :its_shop, :name, :hash)",
                 user=username, its_shop=shop_id, name=name, hash=hashed(_good(password, username)))

    def set_password(self, username: str, password: str) -> None:
        username = self._known(username)
        self._do("UPDATE logins SET password_hash = :hash, tries = 0, wait_until = NULL WHERE username = :user",
                 user=username, hash=hashed(_good(password, username)))
        self._do("DELETE FROM sessions WHERE username = :user", user=username)

    def switch(self, username: str, on: bool) -> None:
        username = self._known(username)
        self._do("UPDATE logins SET active = :active WHERE username = :user", user=username, active=int(on))
        self._do("DELETE FROM sessions WHERE username = :user", user=username)

    def all(self) -> list[Account]:
        return [Account(user, shop, name, bool(active)) for user, shop, name, active in
                self._do("SELECT username, shop_id, name, active FROM logins ORDER BY shop_id, username")]

    def _known(self, username: str) -> str:
        username = username.strip().casefold()
        if not self._do("SELECT 1 FROM logins WHERE username = :user", user=username):
            raise ValueError(f"There is no login called {username}.")
        return username


def _text(at: datetime) -> str:
    """Always the same time zone and length, so that later is also greater."""
    return at.astimezone(INDIA).isoformat(timespec="microseconds")
