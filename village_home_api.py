"""Online Village private home API; PostgreSQL through server-only DATABASE_URL."""
import json
from aiohttp import web
from village_auth_api import db, current_resident, payload

WALL = {'cream', 'mint', 'sky', 'peach', 'lavender'}
FLOOR = {'oak', 'white', 'walnut', 'sage'}
FURNITURE = {'sofa', 'table', 'bed', 'bookshelf', 'plant', 'lamp', 'rug', 'chair'}
MAX_ITEMS = 25


def defaults():
    return {'wall': 'cream', 'floor': 'oak', 'furniture': [
        {'id': 'starter-sofa', 'type': 'sofa', 'x': 28, 'y': 57},
        {'id': 'starter-table', 'type': 'table', 'x': 49, 'y': 59},
        {'id': 'starter-bed', 'type': 'bed', 'x': 76, 'y': 39},
        {'id': 'starter-plant', 'type': 'plant', 'x': 12, 'y': 30},
    ]}


def normalize(value):
    if not isinstance(value, dict):
        raise ValueError('Invalid home data')
    wall, floor, items = value.get('wall'), value.get('floor'), value.get('furniture')
    if wall not in WALL or floor not in FLOOR or not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise ValueError('Invalid wall, floor or item count')
    seen, clean = set(), []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError('Invalid furniture')
        ident, typ, x, y = item.get('id'), item.get('type'), item.get('x'), item.get('y')
        if (not isinstance(ident, str) or not (1 <= len(ident) <= 48)
                or not all(ch.isalnum() or ch in '-_' for ch in ident)
                or ident in seen or typ not in FURNITURE
                or isinstance(x, bool) or isinstance(y, bool)
                or not isinstance(x, (float, int)) or not isinstance(y, (float, int))
                or not (6 <= x <= 94 and 16 <= y <= 84)):
            raise ValueError('Invalid furniture item')
        seen.add(ident)
        clean.append({'id': ident, 'type': typ, 'x': round(x, 2), 'y': round(y, 2)})
    return {'wall': wall, 'floor': floor, 'furniture': clean}


def home_public(row):
    data = row['layout']
    if isinstance(data, str):
        data = json.loads(data)
    return {'home': data, 'updated_at': row['updated_at'].isoformat()}


async def read_home(request):
    with db() as con:
        resident = current_resident(con, request)
        if not resident:
            return web.json_response({'error': '住民ログインが必要です。'}, status=401)
        row = con.execute('''INSERT INTO village.homes (resident_id, layout)
          VALUES (%s, %s::jsonb) ON CONFLICT (resident_id)
          DO UPDATE SET resident_id = EXCLUDED.resident_id
          RETURNING layout, updated_at''', (resident['id'], json.dumps(defaults()))).fetchone()
    return web.json_response(home_public(row), headers={'Cache-Control': 'no-store'})


async def save_home(request):
    value = await payload(request)
    try:
        layout = normalize(value)
    except ValueError:
        return web.json_response({'error': '家具や色の設定を確認してください。'}, status=400)
    with db() as con:
        resident = current_resident(con, request)
        if not resident:
            return web.json_response({'error': '住民ログインが必要です。'}, status=401)
        row = con.execute('''INSERT INTO village.homes (resident_id, layout, updated_at)
          VALUES (%s, %s::jsonb, now())
          ON CONFLICT (resident_id) DO UPDATE
          SET layout = EXCLUDED.layout, updated_at = now()
          RETURNING layout, updated_at''', (resident['id'], json.dumps(layout))).fetchone()
    return web.json_response(home_public(row), headers={'Cache-Control': 'no-store'})


def register_home(app):
    app.router.add_get('/api/village/my-home', read_home)
    app.router.add_put('/api/village/my-home', save_home)
