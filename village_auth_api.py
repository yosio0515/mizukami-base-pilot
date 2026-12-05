"""Online Village development account API backed by Supabase PostgreSQL.

This replaces the temporary SQLite identity store. No old accounts are migrated.
Connect ONLY from Render with a server-side DATABASE_URL; never expose that URL
in browser JavaScript or a public repository. Not a general identity provider.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import unicodedata
import uuid
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row
from aiohttp import web

SESSION_SECONDS = 30 * 24 * 3600
HASH_ROUNDS = 310_000
MAX_JSON = 6000
_FAILED = {}


@contextmanager
def db():
    url = os.environ.get('DATABASE_URL')
    if not url:
        raise RuntimeError('DATABASE_URL is not configured')
    with psycopg.connect(url, connect_timeout=12, sslmode='require', row_factory=dict_row) as con:
        yield con


def err(message, status=400):
    return web.json_response({'error': message}, status=status, headers={'Cache-Control': 'no-store'})


def check_origin(request):
    origin = request.headers.get('Origin')
    if origin and origin != f'{request.scheme}://{request.host}':
        forwarded = request.headers.get('X-Forwarded-Proto', '').split(',')[0].strip()
        if origin != f'{forwarded}://{request.host}':
            raise web.HTTPForbidden(text='Invalid origin')


async def payload(request):
    check_origin(request)
    if request.content_type != 'application/json':
        raise web.HTTPUnsupportedMediaType()
    if request.content_length and request.content_length > MAX_JSON:
        raise web.HTTPRequestEntityTooLarge(max_size=MAX_JSON, actual_size=request.content_length)
    try:
        p = await request.json()
    except (ValueError, json.JSONDecodeError):
        raise web.HTTPBadRequest(text='Invalid JSON')
    if not isinstance(p, dict):
        raise web.HTTPBadRequest(text='Invalid object')
    return p


def nickname_of(p):
    name = unicodedata.normalize('NFKC', str(p.get('nickname', ''))).strip()
    if not 2 <= len(name) <= 16 or re.search(r'[\x00-\x1f\x7f]', name):
        raise ValueError('ニックネームは2〜16文字で入力してください。')
    return name


def password_of(p):
    pwd = p.get('password', '')
    if not isinstance(pwd, str) or not (8 <= len(pwd) <= 128):
        raise ValueError('パスワードは8〜128文字で入力してください。')
    return pwd


def hash_password(pwd):
    salt = secrets.token_hex(16)
    value = hashlib.pbkdf2_hmac('sha256', pwd.encode('utf-8'), bytes.fromhex(salt), HASH_ROUNDS).hex()
    return f'pbkdf2_sha256${HASH_ROUNDS}${salt}${value}'


def verify_password(pwd, stored):
    try:
        scheme, rounds, salt, value = stored.split('$')
        if scheme != 'pbkdf2_sha256' or not 100_000 <= int(rounds) <= 1_000_000:
            return False
        actual = hashlib.pbkdf2_hmac('sha256', pwd.encode('utf-8'), bytes.fromhex(salt), int(rounds)).hex()
        return hmac.compare_digest(actual, value)
    except (AttributeError, ValueError, TypeError):
        return False


def resident_public(row):
    return {'resident_id': str(row['id']), 'resident_no': str(row['resident_no']).zfill(6),
            'nickname': row['display_name'], 'bio': row['bio'],
            'interests': list(row['interests'] or [])}


def set_session(resp, con, resident_id, request):
    raw = secrets.token_urlsafe(32)
    digest = hashlib.sha256(raw.encode()).hexdigest()
    con.execute('INSERT INTO village.sessions (token_hash,resident_id,expires_at) '
                'VALUES (%s,%s,now()+(%s * interval \'1 second\'))',
                (digest, resident_id, SESSION_SECONDS))
    secure = request.secure or request.headers.get('X-Forwarded-Proto', '').split(',')[0].strip() == 'https'
    resp.set_cookie('ov_resident_session', raw, max_age=SESSION_SECONDS,
                    httponly=True, secure=secure, samesite='Lax', path='/')
    return resp


def current_resident(con, request):
    raw = request.cookies.get('ov_resident_session', '')
    if not raw:
        return None
    digest = hashlib.sha256(raw.encode()).hexdigest()
    return con.execute('''SELECT r.* FROM village.residents r
      JOIN village.sessions s ON s.resident_id = r.id
      WHERE s.token_hash = %s AND s.expires_at > now()''', (digest,)).fetchone()


def throttle(request):
    ip = request.remote or 'unknown'
    now = time.monotonic()
    times = [t for t in _FAILED.get(ip, []) if now - t < 900]
    _FAILED[ip] = times
    if len(_FAILED) > 3000:
        _FAILED.clear()
    return len(times) >= 8


def failed(request):
    _FAILED.setdefault(request.remote or 'unknown', []).append(time.monotonic())


async def signup(request):
    if throttle(request):
        return err('試行回数が多すぎます。15分後にお試しください。', 429)
    p = await payload(request)
    try:
        nick, pwd = nickname_of(p), password_of(p)
    except ValueError as e:
        return err(str(e))
    # First-stage compatibility: existing form's nickname is also a unique login ID.
    # In a later stage login_id and display_name can be edited separately.
    with db() as con:
        existing = con.execute('SELECT id FROM village.residents WHERE lower(login_id)=lower(%s)',
                               (nick,)).fetchone()
        if existing:
            return err('このニックネームは使用されています。', 409)
        try:
            row = con.execute('''INSERT INTO village.residents
               (login_id, display_name, password_hash)
               VALUES (%s,%s,%s)
               RETURNING *''', (nick, nick, hash_password(pwd))).fetchone()
        except psycopg.errors.UniqueViolation:
            return err('このニックネームは使用されています。', 409)
        resp = web.json_response({'ok': True, 'resident': resident_public(row)},
                                 headers={'Cache-Control': 'no-store'})
        return set_session(resp, con, row['id'], request)


async def login(request):
    if throttle(request):
        return err('試行回数が多すぎます。15分後にお試しください。', 429)
    p = await payload(request)
    try:
        nick, pwd = nickname_of(p), password_of(p)
    except ValueError:
        failed(request)
        return err('ニックネームかパスワードが違います。', 401)
    with db() as con:
        row = con.execute('SELECT * FROM village.residents WHERE lower(login_id)=lower(%s)',
                          (nick,)).fetchone()
        if not row:
            # Work toward similar response time for non-existent accounts.
            verify_password(pwd, 'pbkdf2_sha256$310000$' + '0' * 32 + '$' + '0' * 64)
        if not row or not verify_password(pwd, row['password_hash']):
            failed(request)
            return err('ニックネームかパスワードが違います。', 401)
        resp = web.json_response({'ok': True, 'resident': resident_public(row)},
                                 headers={'Cache-Control': 'no-store'})
        return set_session(resp, con, row['id'], request)


async def whoami(request):
    with db() as con:
        row = current_resident(con, request)
        return web.json_response({'resident': resident_public(row) if row else None},
                                 headers={'Cache-Control': 'no-store'})


async def save_profile(request):
    p = await payload(request)
    bio, tags = p.get('bio', ''), p.get('interests', [])
    if (not isinstance(bio, str) or len(bio) > 160 or not isinstance(tags, list)
            or len(tags) > 8 or any(not isinstance(x, str) or len(x) > 30 for x in tags)):
        return err('プロフィールの入力内容を確認してください。')
    tags = list(dict.fromkeys(x.strip() for x in tags if x.strip()))
    with db() as con:
        row = current_resident(con, request)
        if not row:
            return err('ログインしてください。', 401)
        updated = con.execute('''UPDATE village.residents
            SET bio=%s, interests=%s, updated_at=now() WHERE id=%s RETURNING *''',
            (bio.strip(), tags, row['id'])).fetchone()
        return web.json_response({'ok': True, 'resident': resident_public(updated)},
                                 headers={'Cache-Control': 'no-store'})


async def logout(request):
    await payload(request)
    raw = request.cookies.get('ov_resident_session', '')
    if raw:
        with db() as con:
            con.execute('DELETE FROM village.sessions WHERE token_hash=%s',
                        (hashlib.sha256(raw.encode()).hexdigest(),))
    resp = web.json_response({'ok': True}, headers={'Cache-Control': 'no-store'})
    resp.del_cookie('ov_resident_session', path='/')
    return resp


async def public_profile(request):
    rid = request.match_info.get('resident_id', '')
    try:
        uid = uuid.UUID(rid)
    except (ValueError, TypeError):
        return err('住民が見つかりません。', 404)
    with db() as con:
        row = con.execute('SELECT display_name,bio,interests FROM village.residents WHERE id=%s',
                          (uid,)).fetchone()
        if not row:
            return err('住民が見つかりません。', 404)
        return web.json_response({'nickname': row['display_name'], 'bio': row['bio'],
                                  'interests': list(row['interests'] or [])},
                                 headers={'Cache-Control': 'no-store'})


def register(app):
    app.router.add_post('/api/residents/register', signup)
    app.router.add_post('/api/residents/login', login)
    app.router.add_get('/api/residents/me', whoami)
    app.router.add_get('/api/residents/public/{resident_id}', public_profile)
    app.router.add_post('/api/residents/profile', save_profile)
    app.router.add_post('/api/residents/logout', logout)
