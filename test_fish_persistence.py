"""Exercise the real fishing HTTP handler and book API against the test Supabase DB.
Creates a random temporary resident, verifies a catch survives a new client login,
checks guest isolation, and deletes only the test resident. No credentials logged.
"""
import asyncio
import os
import secrets

import aiohttp
from aiohttp import web
import psycopg

from village_auth_api import register as register_auth
from village_fish_api import register_fish
from server import fish_catch


async def main():
    if not os.environ.get('DATABASE_URL'):
        raise RuntimeError('DATABASE_URL missing from GitHub Actions secrets')
    app = web.Application()
    register_auth(app)
    register_fish(app)
    app.router.add_post('/api/village/fish/catch', fish_catch)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '127.0.0.1', 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    base = f'http://127.0.0.1:{port}'
    nickname = 'fish' + secrets.token_hex(6)
    password = secrets.token_urlsafe(24)
    rid = None

    async def req(session, method, path, expected=200, **kw):
        async with session.request(method, base + path, **kw) as resp:
            data = await resp.json()
            assert resp.status == expected, f'{path} status={resp.status} expected={expected}'
            return data

    try:
        async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as first:
            data = await req(first, 'POST', '/api/residents/register', json={'nickname': nickname, 'password': password})
            rid = data['resident']['resident_id']
            book = await req(first, 'GET', '/api/village/fish/book')
            assert book['records'] == {}, 'New resident book should be empty'
            print('PASS: fresh registered resident has empty fishing book')
            catch = await req(first, 'POST', '/api/village/fish/catch', json={'x': 7300/7800, 'y': 1050/4800})
            assert catch['kind'] in ('fish', 'trash') and catch.get('record',{}).get('count') == 1
            species = catch['id']
            record = catch['record']
            book = await req(first, 'GET', '/api/village/fish/book')
            assert book['records'][species]['count'] == 1
            assert book['records'][species]['best'] == record['best']
            print('PASS: actual fishing HTTP handler saved a catch in Supabase')

        # New browser: independent cookie jar. Login with same credentials.
        async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as second:
            before = await req(second, 'GET', '/api/village/fish/book', expected=401)
            assert 'error' in before
            login = await req(second, 'POST', '/api/residents/login', json={'nickname':nickname,'password':password})
            assert login['resident']['resident_id'] == rid
            after = await req(second, 'GET', '/api/village/fish/book')
            assert after['records'][species] == book['records'][species]
            print('PASS: separate browser login retrieved the same fishing record')

        with psycopg.connect(os.environ['DATABASE_URL'], connect_timeout=12, sslmode='require') as con:
            row = con.execute('SELECT catch_count, best_size_cm FROM village.fish_records WHERE resident_id = %s AND species_id = %s', (rid,species)).fetchone()
            assert row and row[0] == 1
            print('PASS: fishing record exists in village.fish_records')
    finally:
        if rid:
            with psycopg.connect(os.environ['DATABASE_URL'], connect_timeout=12, sslmode='require') as con:
                con.execute('DELETE FROM village.residents WHERE id = %s', (rid,))
            print('CLEANUP: temporary test resident and fishing records deleted')
        await runner.cleanup()
    print('SUCCESS: fish persistence and multi-device retrieval verified')

if __name__ == '__main__':
    asyncio.run(main())
