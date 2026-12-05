"""Test the development resident API against Supabase, then delete test data.

Requires DATABASE_URL GitHub Actions secret. No secrets or passwords are printed.
Only test rows created by this run are removed.
"""
import asyncio
import os
import secrets

import aiohttp
from aiohttp import web
import psycopg

from village_auth_api import register


async def main():
    if not os.environ.get('DATABASE_URL'):
        raise RuntimeError('DATABASE_URL is missing')

    app = web.Application()
    register(app)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '127.0.0.1', 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    base = f'http://127.0.0.1:{port}'
    nickname = 'test' + secrets.token_hex(5)
    password = secrets.token_urlsafe(24)
    resident_id = None

    async def api(session, method, path, **kwargs):
        async with session.request(method, base + path, **kwargs) as response:
            data = await response.json()
            if response.status >= 400:
                raise AssertionError(f'{path}: HTTP {response.status}, {data.get("error", "unknown error")}')
            return data

    try:
        async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as session:
            created = await api(session, 'POST', '/api/residents/register', json={
                'nickname': nickname, 'password': password})
            resident = created['resident']
            resident_id = resident['resident_id']
            assert resident['resident_no'].isdigit(), 'Resident number is missing'
            print('PASS: test resident created with a number')

            who = await api(session, 'GET', '/api/residents/me')
            assert who['resident']['resident_id'] == resident_id
            print('PASS: signed-in session persisted')

            updated = await api(session, 'POST', '/api/residents/profile', json={
                'bio': 'テスト用の自己紹介', 'interests': ['釣り', '散歩']})
            assert updated['resident']['bio'] == 'テスト用の自己紹介'
            print('PASS: profile saved')

            other = await api(session, 'GET', '/api/residents/public/' + resident_id)
            assert other['bio'] == 'テスト用の自己紹介'
            assert other['interests'] == ['釣り', '散歩']
            print('PASS: public profile fetched')

            await api(session, 'POST', '/api/residents/logout', json={})
            cleared = await api(session, 'GET', '/api/residents/me')
            assert cleared['resident'] is None
            print('PASS: logout clears session')

            logged_in = await api(session, 'POST', '/api/residents/login', json={
                'nickname': nickname, 'password': password})
            assert logged_in['resident']['resident_id'] == resident_id
            print('PASS: re-login keeps the same resident ID')
    finally:
        # Run cleanup even if one of the assertions failed.
        if resident_id:
            with psycopg.connect(os.environ['DATABASE_URL'], connect_timeout=12, sslmode='require') as conn:
                with conn.cursor() as cur:
                    cur.execute('DELETE FROM village.residents WHERE id = %s', (resident_id,))
            print('CLEANUP: test resident deleted')
        await runner.cleanup()

    print('SUCCESS: Supabase resident registration, login and profile API passed')


if __name__ == '__main__':
    asyncio.run(main())
