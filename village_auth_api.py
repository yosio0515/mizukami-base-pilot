"""Small development-only account API; SQLite storage directory can be configured.

No email, phone or legal names. This is not a production identity provider.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
import unicodedata
from pathlib import Path
from contextlib import contextmanager
from aiohttp import web

DB_FILE = Path(os.environ.get('VILLAGE_DATA_DIR', str(Path(__file__).resolve().parent / 'data'))) / 'residents.sqlite3'
SESSION_SECONDS = 30 * 24 * 3600
MAX_JSON = 6000
_FAILED = {}


@contextmanager
def db():
    DB_FILE.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_FILE, timeout=5)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA journal_mode=WAL')
    con.execute('''CREATE TABLE IF NOT EXISTS residents (
        id TEXT PRIMARY KEY, nickname TEXT NOT NULL, nickname_key TEXT UNIQUE NOT NULL,
        salt TEXT NOT NULL, password_hash TEXT NOT NULL,
        bio TEXT NOT NULL DEFAULT '', interests TEXT NOT NULL DEFAULT '[]',
        created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL)''')
    con.execute('''CREATE TABLE IF NOT EXISTS sessions (
        token_hash TEXT PRIMARY KEY, resident_id TEXT NOT NULL,
        expires_at INTEGER NOT NULL, FOREIGN KEY(resident_id) REFERENCES residents(id))''')
    try:
        with con:
            yield con
    finally:
        con.close()


def err(message, status=400):
    return web.json_response({'error': message}, status=status, headers={'Cache-Control': 'no-store'})


def check_origin(request):
    origin = request.headers.get('Origin')
    if origin and origin != f'{request.scheme}://{request.host}':
        # In a reverse-proxy deployment request.scheme may be http even if browser uses https.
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


def hash_password(pwd, salt):
    return hashlib.pbkdf2_hmac('sha256', pwd.encode('utf-8'), bytes.fromhex(salt), 310000).hex()


def resident_public(row):
    return {'resident_id': row['id'], 'nickname': row['nickname'],
            'bio': row['bio'], 'interests': json.loads(row['interests'])}


def set_session(resp, con, resident_id, request):
    raw = secrets.token_urlsafe(32)
    digest = hashlib.sha256(raw.encode('utf-8')).hexdigest()
    con.execute('INSERT INTO sessions VALUES (?, ?, ?)', (digest, resident_id, int(time.time()) + SESSION_SECONDS))
    con.commit()
    # Render runs behind HTTPS reverse proxy; cookie Secure is mandatory on the public service.
    secure = request.secure or request.headers.get('X-Forwarded-Proto', '').split(',')[0].strip() == 'https'
    resp.set_cookie('ov_resident_session', raw, max_age=SESSION_SECONDS, httponly=True, secure=secure, samesite='Lax', path='/')
    return resp


def current_resident(con, request):
    raw = request.cookies.get('ov_resident_session', '')
    if not raw:
        return None
    digest = hashlib.sha256(raw.encode('utf-8')).hexdigest()
    return con.execute('''SELECT r.* FROM residents r JOIN sessions s ON s.resident_id = r.id
         WHERE s.token_hash = ? AND s.expires_at > ?''', (digest, int(time.time()))).fetchone()


def throttle(request):
    # Basic per-IP brute-force throttle for the small closed beta.
    ip = request.remote or 'unknown'
    now = time.monotonic()
    times = [t for t in _FAILED.get(ip, []) if now - t < 900]
    _FAILED[ip] = times
    if len(times) >= 8:
        return True
    if len(_FAILED) > 3000:
        _FAILED.clear()
    return False


def failed(request):
    ip = request.remote or 'unknown'
    _FAILED.setdefault(ip, []).append(time.monotonic())


async def signup(request):
    if throttle(request):
        return err('試行回数が多すぎます。15分後にお試しください。', 429)
    p = await payload(request)
    try:
        nick, pwd = nickname_of(p), password_of(p)
    except ValueError as e:
        return err(str(e))
    key = nick.casefold()
    with db() as con:
        if con.execute('SELECT 1 FROM residents WHERE nickname_key=?', (key,)).fetchone():
            return err('このニックネームは使用されています。', 409)
        salt = secrets.token_hex(16)
        rid = secrets.token_hex(16)
        now = int(time.time())
        con.execute('INSERT INTO residents VALUES (?,?,?,?,?,?,?,?,?)',
                    (rid,nick,key,salt,hash_password(pwd,salt),'','[]',now,now))
        row = con.execute('SELECT * FROM residents WHERE id=?', (rid,)).fetchone()
        resp = web.json_response({'ok': True, 'resident': resident_public(row)}, headers={'Cache-Control': 'no-store'})
        return set_session(resp, con, rid, request)


async def login(request):
    if throttle(request):
        return err('試行回数が多すぎます。15分後にお試しください。',429)
    p = await payload(request)
    try:
        nick, pwd = nickname_of(p), password_of(p)
    except ValueError:
        failed(request)
        return err('ニックネームかパスワードが違います。',401)
    with db() as con:
        row = con.execute('SELECT * FROM residents WHERE nickname_key=?',(nick.casefold(),)).fetchone()
        if not row:
            # expend comparable hashing effort even for unknown account
            hash_password(pwd, '0'*32)
        if not row or not hmac.compare_digest(hash_password(pwd,row['salt']),row['password_hash']):
            failed(request)
            return err('ニックネームかパスワードが違います。',401)
        resp=web.json_response({'ok': True,'resident':resident_public(row)},headers={'Cache-Control':'no-store'})
        return set_session(resp,con,row['id'],request)


async def whoami(request):
    with db() as con:
        row=current_resident(con,request)
        return web.json_response({'resident': resident_public(row) if row else None}, headers={'Cache-Control':'no-store'})


async def save_profile(request):
    p=await payload(request)
    bio=p.get('bio','')
    tags=p.get('interests',[])
    if not isinstance(bio,str) or len(bio)>160 or not isinstance(tags,list) or len(tags)>8 or any(not isinstance(x,str) or len(x)>30 for x in tags):
        return err('プロフィールの入力内容を確認してください。')
    tags=list(dict.fromkeys(x.strip() for x in tags if x.strip()))
    with db() as con:
        row=current_resident(con,request)
        if not row:return err('ログインしてください。',401)
        con.execute('UPDATE residents SET bio=?,interests=?,updated_at=? WHERE id=?',
                    (bio.strip(),json.dumps(tags,ensure_ascii=False),int(time.time()),row['id']))
        row=con.execute('SELECT * FROM residents WHERE id=?',(row['id'],)).fetchone()
        return web.json_response({'ok':True,'resident':resident_public(row)},headers={'Cache-Control':'no-store'})


async def logout(request):
    await payload(request)
    raw=request.cookies.get('ov_resident_session','')
    with db() as con:
        con.execute('DELETE FROM sessions WHERE token_hash=?',(hashlib.sha256(raw.encode()).hexdigest(),))
    resp=web.json_response({'ok':True},headers={'Cache-Control':'no-store'})
    resp.del_cookie('ov_resident_session', path='/')
    return resp


async def public_profile(request):
    rid = request.match_info.get('resident_id', '')
    if not re.fullmatch(r'[0-9a-f]{32}', rid):
        return err('住民が見つかりません。', 404)
    with db() as con:
        row = con.execute('SELECT nickname,bio,interests FROM residents WHERE id=?', (rid,)).fetchone()
        if row is None:
            return err('住民が見つかりません。', 404)
        return web.json_response({'nickname': row['nickname'], 'bio': row['bio'],
                                  'interests': json.loads(row['interests'])},
                                 headers={'Cache-Control':'no-store'})


def register(app):
    app.router.add_post('/api/residents/register',signup)
    app.router.add_post('/api/residents/login',login)
    app.router.add_get('/api/residents/me',whoami)
    app.router.add_get('/api/residents/public/{resident_id}',public_profile)
    app.router.add_post('/api/residents/profile',save_profile)
    app.router.add_post('/api/residents/logout',logout)
