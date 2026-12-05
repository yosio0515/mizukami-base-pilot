"""Private, resident-owned gardens. Existing home and garden data are separate."""
import json
from aiohttp import web
from village_auth_api import db, current_resident, payload

TYPES = {'flower', 'tree', 'shrub', 'fence', 'path', 'flowerbed', 'farm', 'bench', 'pond'}
MAX_ITEMS = 60


def defaults():
    return {'ground': 'grass', 'items': [
        {'id': 'starter-tree', 'type': 'tree', 'x': 16, 'y': 25},
        {'id': 'starter-flower', 'type': 'flowerbed', 'x': 76, 'y': 28},
        {'id': 'starter-farm', 'type': 'farm', 'x': 72, 'y': 69},
    ]}


def normalize(value):
    if not isinstance(value, dict):
        raise ValueError('Invalid garden')
    ground, items = value.get('ground'), value.get('items')
    if ground not in {'grass', 'meadow', 'earth'} or not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise ValueError('Invalid ground or count')
    seen, clean = set(), []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError('Invalid item')
        ident, typ, x, y = item.get('id'), item.get('type'), item.get('x'), item.get('y')
        if (not isinstance(ident, str) or not 1 <= len(ident) <= 48 or
            not all(c.isalnum() or c in '-_' for c in ident) or ident in seen or typ not in TYPES or
            isinstance(x, bool) or isinstance(y, bool) or
            not isinstance(x, (int, float)) or not isinstance(y, (int, float)) or
            not (5 <= x <= 95 and 8 <= y <= 92)):
            raise ValueError('Invalid item')
        seen.add(ident)
        clean.append({'id': ident, 'type': typ, 'x': round(x, 2), 'y': round(y, 2)})
    return {'ground': ground, 'items': clean}


async def read_garden(request):
    with db() as con:
        resident = current_resident(con, request)
        if not resident:
            return web.json_response({'error': '住民ログインが必要です。'}, status=401)
        row = con.execute('''INSERT INTO village.gardens (resident_id, layout)
            VALUES (%s, %s::jsonb) ON CONFLICT (resident_id)
            DO UPDATE SET resident_id = EXCLUDED.resident_id
            RETURNING layout''', (resident['id'], json.dumps(defaults()))).fetchone()
    layout = row['layout']
    return web.json_response({'garden': json.loads(layout) if isinstance(layout, str) else layout},
                             headers={'Cache-Control': 'no-store'})


async def save_garden(request):
    try:
        garden = normalize(await payload(request))
    except (ValueError, TypeError):
        return web.json_response({'error': 'お庭の配置を確認してください。'}, status=400)
    with db() as con:
        resident = current_resident(con, request)
        if not resident:
            return web.json_response({'error': '住民ログインが必要です。'}, status=401)
        con.execute('''INSERT INTO village.gardens (resident_id, layout, updated_at)
            VALUES (%s, %s::jsonb, now()) ON CONFLICT (resident_id)
            DO UPDATE SET layout=EXCLUDED.layout, updated_at=now()''',
            (resident['id'], json.dumps(garden)))
    return web.json_response({'ok': True}, headers={'Cache-Control': 'no-store'})


def register_garden(app):
    app.router.add_get('/api/village/my-garden', read_garden)
    app.router.add_put('/api/village/my-garden', save_garden)
