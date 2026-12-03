"""Built-in sign-in: users with roles, server-side sessions, login lockout, per-user daily limits
and an audit trail. SQLite in cache/auth.sqlite (Render's free disk is wiped on redeploy, so the
first admin is re-created from ADMIN_EMAIL / ADMIN_PASSWORD at startup)."""
import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

from engine.shared import config

ROLES = ("rm", "manager", "admin")
RANK = {role: i for i, role in enumerate(ROLES)}
MIN_PASSWORD = 10
MAX_FAILURES = 5
LOCK_MINUTES = 15
# OWASP-acceptable scrypt cost that still fits a small (512 MB) server
SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1, "maxmem": 64 * 1024 * 1024, "dklen": 32}
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
USER_FIELDS = ("id", "email", "name", "role", "active", "created_at", "last_login")


class AuthError(Exception):
    pass


def connect(path):
    db = sqlite3.connect(path, check_same_thread=False)
    db.executescript("""
        create table if not exists users (
            id integer primary key autoincrement, email text unique not null, name text not null default '',
            role text not null, password_hash text not null, active integer not null default 1,
            created_at text not null, last_login text);
        create table if not exists sessions (
            token_hash text primary key, user_id integer not null, expires_at text not null);
        create table if not exists login_failures (
            email text primary key, count integer not null, locked_until text);
        create table if not exists usage (
            user_id integer not null, day text not null, kind text not null, count integer not null,
            primary key (user_id, day, kind));
        create table if not exists audit (
            id integer primary key autoincrement, time text not null, user text not null,
            action text not null, detail text not null default '');
    """)
    return db


_db = connect(config.CACHE_DIR / "auth.sqlite")
_lock = threading.RLock()
_dummy_hash = None


def _now():
    return datetime.now(timezone.utc)


def _iso(dt):
    return dt.isoformat(timespec="seconds")


def hash_password(password):
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, **SCRYPT)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password, stored):
    try:
        _, salt, digest = stored.split("$")
        got = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), **SCRYPT)
    except ValueError:
        return False
    return hmac.compare_digest(got.hex(), digest)


def _user(row):
    return dict(zip(USER_FIELDS, row)) if row else None


def _check(email=None, password=None, role=None):
    if email is not None and not EMAIL.fullmatch(email):
        raise AuthError("Enter a valid email address.")
    if password is not None and len(password) < MIN_PASSWORD:
        raise AuthError(f"Passwords need at least {MIN_PASSWORD} characters.")
    if role is not None and role not in ROLES:
        raise AuthError(f"Role must be one of: {', '.join(ROLES)}.")


def create_user(email, password, role="rm", name=""):
    email = email.strip().lower()
    _check(email, password, role)
    with _lock:
        try:
            cur = _db.execute("insert into users (email, name, role, password_hash, created_at) values (?,?,?,?,?)",
                              (email, name.strip(), role, hash_password(password), _iso(_now())))
        except sqlite3.IntegrityError as e:
            raise AuthError("A user with this email already exists.") from e
        _db.commit()
        return get_user(cur.lastrowid)


def get_user(user_id):
    with _lock:
        return _user(_db.execute(f"select {', '.join(USER_FIELDS)} from users where id=?", (user_id,)).fetchone())


def list_users():
    with _lock:
        rows = _db.execute(f"select {', '.join(USER_FIELDS)} from users order by email").fetchall()
    return [_user(r) for r in rows]


def update_user(user_id, role=None, active=None, password=None, name=None):
    _check(password=password, role=role)
    with _lock:
        if get_user(user_id) is None:
            raise AuthError("User not found.")
        if role is not None:
            _db.execute("update users set role=? where id=?", (role, user_id))
        if name is not None:
            _db.execute("update users set name=? where id=?", (name.strip(), user_id))
        if password is not None:
            _db.execute("update users set password_hash=? where id=?", (hash_password(password), user_id))
        if active is not None:
            _db.execute("update users set active=? where id=?", (int(bool(active)), user_id))
        if password is not None or active is False:
            _db.execute("delete from sessions where user_id=?", (user_id,))     # sign them out everywhere
        _db.commit()
    return get_user(user_id)


def ensure_admin(email, password):
    """Creates the first admin when there are no users yet. Returns True if one was created."""
    if not (email and password):
        return False
    with _lock:
        if _db.execute("select count(*) from users").fetchone()[0]:
            return False
        create_user(email, password, "admin", "Admin")
    return True


def authenticate(email, password):
    """The user, or AuthError. Locks the email for LOCK_MINUTES after MAX_FAILURES wrong passwords."""
    global _dummy_hash
    email = (email or "").strip().lower()
    with _lock:
        fail = _db.execute("select count, locked_until from login_failures where email=?", (email,)).fetchone()
        if fail and fail[1] and datetime.fromisoformat(fail[1]) > _now():
            raise AuthError(f"Too many failed sign-ins. Try again in {LOCK_MINUTES} minutes.")
        row = _db.execute(f"select {', '.join(USER_FIELDS)}, password_hash from users where email=?",
                          (email,)).fetchone()
    if row is None:
        _dummy_hash = _dummy_hash or hash_password(secrets.token_hex(8))
        verify_password(password or "", _dummy_hash)          # same work as a real check: no user-exists timing leak
        ok = False
    else:
        ok = bool(row[4]) and verify_password(password or "", row[-1])
    with _lock:
        if not ok:
            count = (fail[0] if fail else 0) + 1
            locked = _iso(_now() + timedelta(minutes=LOCK_MINUTES)) if count >= MAX_FAILURES else None
            _db.execute("insert or replace into login_failures values (?,?,?)",
                        (email, 0 if locked else count, locked))
            _db.commit()
            raise AuthError("Incorrect email or password.")
        _db.execute("delete from login_failures where email=?", (email,))
        _db.execute("update users set last_login=? where id=?", (_iso(_now()), row[0]))
        _db.commit()
    return get_user(row[0])


def _token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(user_id):
    token = secrets.token_urlsafe(32)
    with _lock:
        _db.execute("delete from sessions where expires_at < ?", (_iso(_now()),))
        _db.execute("insert into sessions values (?,?,?)",
                    (_token_hash(token), user_id, _iso(_now() + timedelta(hours=config.AUTH_SESSION_HOURS))))
        _db.commit()
    return token


def user_for_token(token):
    if not token:
        return None
    with _lock:
        row = _db.execute(
            f"select {', '.join('u.' + f for f in USER_FIELDS)} from sessions s join users u on u.id = s.user_id "
            "where s.token_hash=? and s.expires_at > ? and u.active = 1",
            (_token_hash(token), _iso(_now()))).fetchone()
    return _user(row)


def delete_session(token):
    with _lock:
        _db.execute("delete from sessions where token_hash=?", (_token_hash(token or ""),))
        _db.commit()


def limits():
    return {"analysis": config.LIMIT_ANALYSES_PER_DAY, "chat": config.LIMIT_CHATS_PER_DAY}


def usage_today(user):
    day = _now().date().isoformat()
    with _lock:
        rows = dict(_db.execute("select kind, count from usage where user_id=? and day=?", (user["id"], day)))
    return {kind: {"used": rows.get(kind, 0), "limit": None if user["role"] == "admin" else limit}
            for kind, limit in limits().items()}


def charge(user, kind):
    """Counts one use of `kind` today; AuthError when the user's daily limit is reached (admins: no limit)."""
    day, limit = _now().date().isoformat(), limits()[kind]
    with _lock:
        row = _db.execute("select count from usage where user_id=? and day=? and kind=?",
                          (user["id"], day, kind)).fetchone()
        used = row[0] if row else 0
        if user["role"] != "admin" and used >= limit:
            raise AuthError(f"Daily limit reached: {limit} {kind} requests per user. It resets at midnight UTC.")
        _db.execute("insert or replace into usage values (?,?,?,?)", (user["id"], day, kind, used + 1))
        _db.commit()


def audit(user, action, detail=""):
    who = user["email"] if isinstance(user, dict) else str(user)
    with _lock:
        _db.execute("insert into audit (time, user, action, detail) values (?,?,?,?)",
                    (_iso(_now()), who, action, str(detail)[:500]))
        _db.commit()


def recent_audit(limit=200):
    with _lock:
        rows = _db.execute("select time, user, action, detail from audit order by id desc limit ?", (limit,)).fetchall()
    return [dict(zip(("time", "user", "action", "detail"), r)) for r in rows]
