"""Team-only bulletin API. Requires a server-side shared secret for every operation.
SQLite on Render free tier is ephemeral; not ready for public release.
"""
import base64
import binascii
import hashlib
import os
import re
import secrets
import sqlite3
import time
from pathlib import Path
from aiohttp import web

DB_PATH = Path(os.environ.get('VILLAGE_NOTICE_DB', str(Path(__file__).with_name('village_notices.sqlite3'))))
CATEGORIES = {'情報交換','イベント','教えて・教えます','募集','地域情報','作品紹介'}
AREAS = {'central','industry','commerce','nature','transport','event','homes'}
SCOPES = {'オンライン','現地','両方'}
TOKEN_RE = re.compile(r'^[a-f0-9]{32}$')
ID_RE = re.compile(r'^[a-f0-9]{24}$')
MAX_IMAGE_BYTES = 180_000
MAX_REQUEST_BYTES = 280_000


def require_team_access(request):
    secret = os.environ.get('VILLAGE_TEST_PASSWORD', '')
    if not secret:
        raise web.HTTPServiceUnavailable(text='掲示板のチームアクセス設定が未完了です。')
    supplied = request.headers.get('X-Village-Test-Key', '')
    if not supplied or not secrets.compare_digest(supplied, secret):
        raise web.HTTPForbidden(text='開発チーム用のアクセスキーが必要です。')


def db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.execute('PRAGMA busy_timeout=10000')
    con.execute('PRAGMA journal_mode=WAL')
    con.execute('''CREATE TABLE IF NOT EXISTS village_notices (
      id TEXT PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL,
      category TEXT NOT NULL, area TEXT NOT NULL, scope TEXT NOT NULL,
      author TEXT NOT NULL, owner_digest TEXT NOT NULL, created_at INTEGER NOT NULL,
      image TEXT
    )''')
    # Backward-compatible migration for bulletin databases created by Ver.2.
    columns={row[1] for row in con.execute('PRAGMA table_info(village_notices)')}
    if 'image' not in columns:
        con.execute('ALTER TABLE village_notices ADD COLUMN image TEXT')
    con.execute('CREATE INDEX IF NOT EXISTS idx_village_notices_created ON village_notices(created_at DESC)')
    return con


def output(row):
    return dict(zip(('id','title','body','category','area','scope','author','created_at','image'), row))


def validated_image(value):
    if value in (None, ''):
        return None
    if not isinstance(value,str) or not value.startswith('data:image/jpeg;base64,'):
        raise web.HTTPBadRequest(text='画像はJPEG形式で送信してください。')
    b64=value[len('data:image/jpeg;base64,'):]
    if len(b64)>MAX_IMAGE_BYTES*4//3+8:
        raise web.HTTPBadRequest(text='画像が大きすぎます。')
    try:
        raw=base64.b64decode(b64,validate=True)
    except (ValueError,binascii.Error):
        raise web.HTTPBadRequest(text='画像データが不正です。')
    if not (100<=len(raw)<=MAX_IMAGE_BYTES and raw[:3]==b'\xff\xd8\xff' and raw[-2:]==b'\xff\xd9'):
        raise web.HTTPBadRequest(text='有効なJPEG画像を指定してください。')
    return value


async def get_posts(request):
    require_team_access(request)
    with db() as con:
        rows = con.execute('''SELECT id,title,body,category,area,scope,author,created_at,image
                              FROM village_notices ORDER BY created_at DESC LIMIT 100''').fetchall()
    return web.json_response({'posts':[output(r) for r in rows]},headers={'Cache-Control':'no-store'})


async def create_post(request):
    require_team_access(request)
    if request.content_length is not None and request.content_length > MAX_REQUEST_BYTES:
        raise web.HTTPRequestEntityTooLarge(max_size=MAX_REQUEST_BYTES,actual_size=request.content_length)
    try:
        obj=await request.json()
    except (ValueError, UnicodeError):
        raise web.HTTPBadRequest(text='投稿データが不正です。')
    if not isinstance(obj,dict):
        raise web.HTTPBadRequest(text='投稿データが不正です。')
    title=obj.get('title');body=obj.get('body');author=obj.get('author')
    category=obj.get('category');area=obj.get('area');scope=obj.get('scope');token=obj.get('token')
    if not isinstance(title,str) or not (1<=len(title.strip())<=60):raise web.HTTPBadRequest(text='タイトルは1〜60文字です。')
    if not isinstance(body,str) or not (1<=len(body.strip())<=500):raise web.HTTPBadRequest(text='本文は1〜500文字です。')
    if not isinstance(author,str) or not (1<=len(author.strip())<=20):raise web.HTTPBadRequest(text='名前は1〜20文字です。')
    if category not in CATEGORIES or area not in AREAS or scope not in SCOPES:raise web.HTTPBadRequest(text='分類が不正です。')
    if not isinstance(token,str) or not TOKEN_RE.fullmatch(token):raise web.HTTPBadRequest(text='投稿の識別情報がありません。')
    picture=validated_image(obj.get('image'))
    ident=secrets.token_hex(12);created=int(time.time()*1000)
    row=(ident,title.strip(),body.strip(),category,area,scope,author.strip(),hashlib.sha256(token.encode()).hexdigest(),created,picture)
    with db() as con:
        con.execute('''INSERT INTO village_notices
          (id,title,body,category,area,scope,author,owner_digest,created_at,image)
          VALUES(?,?,?,?,?,?,?,?,?,?)''',row)
    return web.json_response({'post':output((ident,title.strip(),body.strip(),category,area,scope,author.strip(),created,picture))},status=201)


async def delete_post(request):
    require_team_access(request)
    ident=request.match_info['ident']
    if not ID_RE.fullmatch(ident):raise web.HTTPNotFound()
    try:obj=await request.json()
    except (ValueError,UnicodeError):raise web.HTTPBadRequest()
    if not isinstance(obj,dict):raise web.HTTPBadRequest()
    with db() as con:
        result=con.execute('DELETE FROM village_notices WHERE id=?',(ident,))
        if result.rowcount==0:raise web.HTTPNotFound()
    return web.json_response({'ok':True})


def register(app):
    app.router.add_get('/api/village/notices',get_posts)
    app.router.add_post('/api/village/notices',create_post)
    app.router.add_delete('/api/village/notices/{ident}',delete_post)
