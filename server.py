"""Mizukami Base: up-to-ten-person real-time proof of concept."""
import asyncio
import base64
import binascii
import json
import os
import re
import secrets
import time
import random
import math
from pathlib import Path
from aiohttp import web, WSMsgType
from board_api import register as register_boards
from village_notice_api import register as register_village_notices
from village_auth_api import register as register_resident_auth, db as resident_db, current_resident
from village_fish_api import register_fish, save_fish_catch
from village_home_api import register_home
from village_garden_api import register_garden
ROOT = Path(__file__).resolve().parent
ROOMS = {}
WORLD = {}  # Room-scoped, in-memory demo state. Resets on restart.
DRAW_LIMIT = 1500
MAX_CHAT = 80
MAX_PLAYERS = 10
FISH_SPECIES = [{'id': 'aji', 'name': 'アジ', 'star': 1, 'min': 12, 'max': 42, 'weight': 38}, {'id': 'iwashi', 'name': 'イワシ', 'star': 1, 'min': 8, 'max': 28, 'weight': 36}, {'id': 'saba', 'name': 'サバ', 'star': 1, 'min': 20, 'max': 55, 'weight': 32}, {'id': 'kisu', 'name': 'キス', 'star': 1, 'min': 10, 'max': 32, 'weight': 27}, {'id': 'haze', 'name': 'ハゼ', 'star': 1, 'min': 8, 'max': 28, 'weight': 25}, {'id': 'mebaru', 'name': 'メバル', 'star': 2, 'min': 14, 'max': 38, 'weight': 21}, {'id': 'kasago', 'name': 'カサゴ', 'star': 2, 'min': 12, 'max': 45, 'weight': 19}, {'id': 'karei', 'name': 'カレイ', 'star': 2, 'min': 22, 'max': 65, 'weight': 18}, {'id': 'tachiuo', 'name': 'タチウオ', 'star': 2, 'min': 60, 'max': 145, 'weight': 15}, {'id': 'fugu', 'name': 'フグ', 'star': 2, 'min': 14, 'max': 55, 'weight': 15}, {'id': 'suzuki', 'name': 'スズキ', 'star': 3, 'min': 35, 'max': 100, 'weight': 12}, {'id': 'madai', 'name': 'マダイ', 'star': 3, 'min': 28, 'max': 100, 'weight': 11}, {'id': 'hirame', 'name': 'ヒラメ', 'star': 3, 'min': 30, 'max': 110, 'weight': 10}, {'id': 'buri', 'name': 'ブリ', 'star': 3, 'min': 45, 'max': 140, 'weight': 9}, {'id': 'katsuo', 'name': 'カツオ', 'star': 3, 'min': 35, 'max': 95, 'weight': 8}, {'id': 'maguro', 'name': 'マグロ', 'star': 4, 'min': 80, 'max': 250, 'weight': 3}, {'id': 'manta', 'name': 'マンタ', 'star': 4, 'min': 130, 'max': 370, 'weight': 2}, {'id': 'coelacanth', 'name': 'シーラカンス', 'star': 5, 'min': 100, 'max': 220, 'weight': 0}, {'id': 'whaleshark', 'name': 'ジンベエザメ', 'star': 5, 'min': 450, 'max': 1100, 'weight': 0}, {'id': 'otter', 'name': 'ラッコ', 'star': 5, 'min': 65, 'max': 125, 'weight': 0}]
FISH_TRASH = [{'id': 'boot', 'name': '長靴'}, {'id': 'can', 'name': '空き缶'}, {'id': 'bottle', 'name': 'ペットボトル'}, {'id': 'seaweed', 'name': 'からまった海藻'}, {'id': 'tire', 'name': '古タイヤ'}]

MAX_AVATAR_BYTES = 24000
ROOM_RE = re.compile(r'^[a-zA-Z0-9_-]{1,32}$')

# v2.2: coordinates are normalized across the 7800x4800 wide-world canvas.
WORLD_W, WORLD_H = 7800.0, 4800.0
# Seven-zone, road-free map and synchronized vintage tram.
HUBS=((3530,2560,155,145,125),(2870,1240,155,145,125),(4330,2560,155,145,125),(5120,1900,325,155,165),(3350,1650,155,145,125))
# Matching Catmull-Rom route in public/app.js; stops mapped to illustrated landmarks.
STATION_PIXELS=((409,332),(620,351),(1007,359),(1115,556),(882,632),(685,646),(244,507))
TRAM_STOPS=tuple((px/1448*WORLD_W,py/1086*WORLD_H) for px,py in STATION_PIXELS)
TRAM_SPEED=180.0
TRAM_DWELL=12.0

def curve_position(i,f):
    n=len(TRAM_STOPS)
    p0,p1,p2,p3=(TRAM_STOPS[(i+j)%n] for j in (-1,0,1,2))
    def q(k):
        a,b,c,d=p0[k],p1[k],p2[k],p3[k]
        return .5*((2*b)+(-a+c)*f+(2*a-5*b+4*c-d)*f*f+(-a+3*b-3*c+d)*f*f*f)
    return (q(0),q(1))

TRAM_LEGS=[]
for i in range(len(TRAM_STOPS)):
    length=0.0;last=curve_position(i,0)
    for k in range(1,49):
        p=curve_position(i,k/48)
        length+=math.hypot(p[0]-last[0],p[1]-last[1]);last=p
    TRAM_LEGS.append(length/TRAM_SPEED)
TRAM_CYCLE=sum(TRAM_LEGS)+len(TRAM_LEGS)*TRAM_DWELL

def tram_state():
    t=time.time()%TRAM_CYCLE
    for i,a in enumerate(TRAM_STOPS):
        if t<TRAM_DWELL:return a,i
        t-=TRAM_DWELL
        if t<TRAM_LEGS[i]:return curve_position(i,t/TRAM_LEGS[i]),-1
        t-=TRAM_LEGS[i]
    return TRAM_STOPS[0],0

def road_at(x,y):return False

def gravel_at(x,y):return False

def blocked(x,y,scene='outdoor'):
    xx,yy=x*WORLD_W,y*WORLD_H
    if scene=='cafe':return xx<3540 or xx>4260 or yy<2060 or yy>2770
    if xx<35 or xx>WORLD_W-35 or yy<40 or yy>WORLD_H-40:return True
    for hx,hy,half,top,bottom in HUBS:
        if hx-half-25<xx<hx+half+25 and hy-top-25<yy<hy+bottom+25:return True
    return False

def can_build(x,y,homes,owner_id,room=None):
    xx,yy=x*WORLD_W,y*WORLD_H
    if blocked(x,y) or math.hypot(xx-3900,yy-2420)<570:return False
    if any(hx-half-235<xx<hx+half+235 and hy-top-235<yy<hy+bottom+235 for hx,hy,half,top,bottom in HUBS):return False
    if any(math.hypot((x-h['x'])*WORLD_W,(y-h['y'])*WORLD_H)<170 for hid,h in homes.items() if hid!=owner_id):return False
    if room and any(math.hypot((x-p['x'])*WORLD_W,(y-p['y'])*WORLD_H)<70 for p in room.values() if p.get('scene','outdoor')=='outdoor'):return False
    return True

def segment_passable(x1,y1,x2,y2,homes=None,scene="outdoor"):
    d=math.hypot((x2-x1)*WORLD_W,(y2-y1)*WORLD_H)
    count=max(2,math.ceil(d/16))
    for i in range(1,count+1):
        t=i/count;x=x1+(x2-x1)*t;y=y1+(y2-y1)*t
        if blocked(x,y,scene) or (scene=='outdoor' and homes and any(math.hypot((x-h['x'])*WORLD_W,(y-h['y'])*WORLD_H)<75 for h in homes.values())):
            return False
    return True

async def index(request):
    return web.FileResponse(ROOT / 'public' / 'index.html')

async def health(request):
    return web.json_response({'ok': True, 'active_rooms': len(ROOMS)})

async def ws_handler(request):
    room_id = request.query.get('room', 'main')
    is_team_v2 = room_id == 'team-v2'
    if not ROOM_RE.fullmatch(room_id):
        return web.Response(status=400, text='Invalid room')
    secret = os.environ.get('ROOM_PASSWORD', '')
    if secret and not secrets.compare_digest(request.query.get('password', ''), secret):
        return web.Response(status=403, text='Incorrect room password')
    room = ROOMS.setdefault(room_id, {})
    world = WORLD.setdefault(room_id, {'homes': {}, 'strokes': [], 'cafe_seats': {}})
    world.setdefault('cafe_seats', {})
    if len(room) >= MAX_PLAYERS:
        return web.Response(status=409, text='This room is full (10 participants)')
    ws = web.WebSocketResponse(heartbeat=30, max_msg_size=65536)
    await ws.prepare(request)
    # Read the signed-in resident from the protected HttpOnly session cookie.
    with resident_db() as resident_con:
        authenticated = current_resident(resident_con, request)
    authenticated_name = authenticated['display_name'] if authenticated else None
    authenticated_id = str(authenticated['id']) if authenticated else None
    player_id = secrets.token_hex(8)
    owner_token = request.query.get('owner','')
    owner_id = ('owner-' + owner_token) if re.fullmatch(r'[a-f0-9]{24,40}',owner_token) else player_id
    slot = len(room)
    # Start everyone on the shared crossroads near Mizukami Paint.
    if is_team_v2:
        spawn_x,spawn_y=(3940+(slot%5)*12)/WORLD_W,(2710+(slot//5)*12)/WORLD_H
    else:
        spawn_x=(3790+(slot%5)*42)/WORLD_W
        spawn_y=(2540+(slot//5)*50)/WORLD_H
    if not is_team_v2 and blocked(spawn_x,spawn_y):
        spawn_x,spawn_y = 3900/WORLD_W,2720/WORLD_H
    room[player_id] = {'ws': ws, 'x': spawn_x, 'y': spawn_y, 'name': authenticated_name or '参加者', 'avatar': None,'resident_id':authenticated_id,'scene':'outdoor','riding':False,'tram_id':None}

    async def send_all(data):
        packet = json.dumps(data, ensure_ascii=False)
        for participant in list(room.values()):
            if not participant['ws'].closed:
                try:
                    await participant['ws'].send_str(packet)
                except (ConnectionError, RuntimeError):
                    pass

    try:
        await ws.send_json({'type': 'welcome', 'id': player_id, 'scene':'outdoor','riding':False, 'players': [{'id': pid, 'x': p['x'], 'y': p['y'], 'name': p['name'], 'avatar': p['avatar'],'scene':p['scene'],'riding':p['riding'],'tram_id':p.get('tram_id'),'resident_id':p.get('resident_id')} for pid, p in room.items()], 'world': {'homes': world['homes'], 'strokes': world['strokes']}, 'cafe_seats': world['cafe_seats'] if is_team_v2 else {}})
        await send_all({'type': 'join', 'id': player_id, 'x': room[player_id]['x'], 'y': room[player_id]['y'], 'name': authenticated_name or '参加者', 'avatar': None, 'resident_id':authenticated_id, 'scene':'outdoor','riding':False,'tram_id':None})
        last_movement = 0
        last_chat = 0
        last_fish = 0
        last_draw = 0
        last_home = 0
        async for event in ws:
            if event.type != WSMsgType.TEXT:
                if event.type == WSMsgType.ERROR:
                    break
                continue
            try:
                data = json.loads(event.data)
            except (json.JSONDecodeError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            kind = data.get('type')
            now = time.monotonic()
            if kind == 'scene':
                target = data.get('scene')
                if target not in ('outdoor','cafe') or room[player_id].get('riding'):continue
                p=room[player_id]
                if target=='cafe':
                    if is_team_v2:
                        if p['scene']!='outdoor' or math.hypot(p['x']*WORLD_W-4295,p['y']*WORLD_H-2283)>350:continue
                        p['x'],p['y']=540/WORLD_W,620/WORLD_H
                    else:
                        if p['scene']!='outdoor' or math.hypot(p['x']*WORLD_W-3350,p['y']*WORLD_H-1810)>320:continue
                        p['x'],p['y']=3900/WORLD_W,2550/WORLD_H
                else:
                    if p['scene']!='cafe':continue
                    if is_team_v2:p['x'],p['y']=4295/WORLD_W,2365/WORLD_H
                    else:p['x'],p['y']=3350/WORLD_W,1850/WORLD_H
                if is_team_v2 and target=='outdoor':
                    for seat_id, seat in list(world['cafe_seats'].items()):
                        if seat['id']==player_id:world['cafe_seats'].pop(seat_id, None)
                    await send_all({'type':'cafe_state','seats':world['cafe_seats']})
                p['scene']=target
                await send_all({'type':'scene','id':player_id,'scene':target,'x':p['x'],'y':p['y'],'riding':False})
            elif kind == 'cafe' and is_team_v2:
                p = room[player_id]
                if p['scene'] != 'cafe':continue
                seats = world['cafe_seats']
                action = data.get('action')
                if action == 'sit':
                    seat_id = data.get('seat')
                    if seat_id not in ('1','2','3','4'):continue
                    if seat_id in seats and seats[seat_id]['id'] != player_id:
                        await ws.send_json({'type':'cafe_error','message':'その席はほかの住民が使用しています。'})
                        continue
                    for old_id, seat in list(seats.items()):
                        if seat['id']==player_id:seats.pop(old_id,None)
                    seats[seat_id]={'id':player_id,'item':None}
                elif action == 'stand':
                    for old_id, seat in list(seats.items()):
                        if seat['id']==player_id:seats.pop(old_id,None)
                elif action == 'order':
                    item=data.get('item')
                    if item not in ('coffee','latte','tea','cake','pudding'):continue
                    own=next((seat for seat in seats.values() if seat['id']==player_id),None)
                    if not own:continue
                    own['item']=item
                    await send_all({'type':'cafe_bot','id':player_id,'text':{'coffee':'コーヒーをどうぞ ☕','latte':'カフェラテをどうぞ 🥛','tea':'紅茶をどうぞ 🫖','cake':'ケーキをどうぞ 🍰','pudding':'プリンをどうぞ 🍮'}[item]})
                elif action == 'finish':
                    own=next((seat for seat in seats.values() if seat['id']==player_id),None)
                    if not own:continue
                    own['item']=None
                else:continue
                await send_all({'type':'cafe_state','seats':seats})
            elif kind == 'tram':
                action=data.get('action');p=room[player_id]
                if is_team_v2:
                    # V2 tram tracks are client-deterministic and use another route than the old demo.
                    # Broadcast boarding and disembarking to other participants in the same room.
                    if p['scene']!='outdoor':continue
                    if action=='board' and not p['riding'] and data.get('tram_id') in (1,2):
                        try:x,y=float(data['x']),float(data['y'])
                        except (KeyError,TypeError,ValueError):continue
                        if not (0<=x<=1 and 0<=y<=1):continue
                        if math.hypot((x-p['x'])*WORLD_W,(y-p['y'])*WORLD_H)>420:continue
                        p['riding']=True;p['tram_id']=data['tram_id'];p['x'],p['y']=x,y
                        last_movement=now
                        await send_all({'type':'tram','id':player_id,'riding':True,'tram_id':p['tram_id'],'x':x,'y':y})
                    elif action=='leave' and p['riding']:
                        try:x,y=float(data['x']),float(data['y'])
                        except (KeyError,TypeError,ValueError):continue
                        if not (0<=x<=1 and 0<=y<=1):continue
                        if math.hypot((x-p['x'])*WORLD_W,(y-p['y'])*WORLD_H)>470:continue
                        p['riding']=False;p['tram_id']=None;p['x'],p['y']=x,y
                        last_movement=now
                        await send_all({'type':'tram','id':player_id,'riding':False,'tram_id':None,'x':x,'y':y})
                    continue
                pos,stop=tram_state()
                if p['scene']!='outdoor' or stop<0:continue
                if action=='board' and not p['riding'] and math.hypot(p['x']*WORLD_W-pos[0],p['y']*WORLD_H-pos[1])<220:
                    p['riding']=True
                    await send_all({'type':'tram','id':player_id,'riding':True,'x':p['x'],'y':p['y']})
                elif action=='leave' and p['riding']:
                    p['riding']=False
                    p['x'],p['y']=pos[0]/WORLD_W,(pos[1]+115)/WORLD_H
                    await send_all({'type':'tram','id':player_id,'riding':False,'x':p['x'],'y':p['y']})
            elif kind == 'move' and now - last_movement >= .025:
                try:
                    x, y = float(data['x']), float(data['y'])
                except (ValueError, TypeError, KeyError):
                    continue
                if not (0 <= x <= 1 and 0 <= y <= 1):
                    continue
                p = room.get(player_id)
                if p is not None and p.get('riding') and not is_team_v2:continue
                if p is None:
                    break
                # Limit speed to ~0.65 arena widths per second, with some latency allowance.
                delta = max(.025, min(now - last_movement if last_movement else .05, .15))
                # Team V2 is a prototype with client-side collision and tram positions.
                # Rejecting position packets using the older map's step limits caused
                # permanent desync whenever a client skipped frames or boarded a tram.
                # Other (legacy) rooms retain the original movement speed check.
                if not is_team_v2 and math.hypot((x-p['x'])*WORLD_W,(y-p['y'])*WORLD_H) > 160 * delta + 24:
                    continue
                # Team V2 uses its own client-side map collisions; do not apply old-map blockers.
                if is_team_v2:
                    if p['scene']!='outdoor' or not (35<=x*WORLD_W<=WORLD_W-35 and 40<=y*WORLD_H<=WORLD_H-40):continue
                elif not segment_passable(p['x'],p['y'],x,y,world['homes'],p['scene']):
                    continue
                p['x'], p['y'] = x, y
                last_movement = now
                await send_all({'type': 'move', 'id': player_id, 'x': x, 'y': y,'scene':p['scene']})
            elif kind == 'chat' and now - last_chat >= .45:
                msg = data.get('text')
                if not isinstance(msg, str):
                    continue
                msg = msg.strip()[:MAX_CHAT]
                if not msg:
                    continue
                last_chat = now
                packet=json.dumps({'type':'chat','id':player_id,'text':msg,'at':int(time.time()*1000)},ensure_ascii=False)
                for other in room.values():
                    if other['scene']==room[player_id]['scene'] and not other['ws'].closed:
                        await other['ws'].send_str(packet)

            elif kind == 'fish':
                # Validate reported pier position instead of silently ignoring stale server positions.
                # In this team-only prototype the client reports its latest local position on catch.
                p = room[player_id]
                error = None
                if not is_team_v2 or p['scene'] != 'outdoor' or p.get('riding'):
                    error = '屋外の釣り場から参加してください。'
                elif now - last_fish < 2.6:
                    error = '少し時間を空けて、もう一度お試しください。'
                else:
                    try:
                        x, y = float(data['x']), float(data['y'])
                        if not (math.isfinite(x) and math.isfinite(y) and 0 <= x <= 1 and 0 <= y <= 1):
                            raise ValueError('position out of bounds')
                    except (KeyError, TypeError, ValueError):
                        error = '釣り場の位置情報を読み取れません。'
                    else:
                        xx, yy = x * WORLD_W, y * WORLD_H
                        if not (7090 < xx < 7640 and abs(yy - 1050) < 135):
                            error = '大桟橋の釣り場から釣ってください。'
                        else:
                            p['x'], p['y'] = x, y
                            last_movement = now
                            await send_all({'type':'move','id':player_id,'x':x,'y':y,'scene':'outdoor'})
                if error is not None:
                    await ws.send_json({'type':'fish_error','id':player_id,'message':error})
                    continue
                last_fish = now
                if random.random() < .12:
                    f = random.choice(FISH_TRASH)
                    result = {'kind':'trash','id':f['id'],'name':f['name']}
                else:
                    candidates = [f for f in FISH_SPECIES if f['star'] < 5 and f['weight'] > 0]
                    f = random.choices(candidates, weights=[v['weight'] for v in candidates], k=1)[0]
                    size = round(random.uniform(f['min'], f['max']), 1)
                    result = {'kind':'fish','id':f['id'],'name':f['name'],'size':size,'star':f['star']}
                await ws.send_json({'type':'fish_result','id':player_id,**result})
            elif kind == 'home' and room[player_id]['scene']=='outdoor' and not room[player_id]['riding'] and now - last_home >= .6:
                pos = data.get('pos')
                if pos is not None:
                    if not isinstance(pos, dict):
                        continue
                    try:
                        hx = float(pos['x']); hy = float(pos['y'])
                    except (KeyError, ValueError, TypeError):
                        continue
                    if not can_build(hx,hy,world['homes'],owner_id,room):
                        await ws.send_json({'type':'home_error','message':'その場所は建築できないよ。草地の空き地を選んでね！'})
                        continue
                    pos = {'x':round(hx,4),'y':round(hy,4)}
                last_home = now
                if pos is None:
                    world['homes'].pop(owner_id, None)
                else:
                    pos['name'] = room[player_id]['name']
                    world['homes'][owner_id] = pos
                await send_all({'type':'home','id':owner_id,'pos':pos})
            elif kind == 'draw' and now - last_draw >= .012:
                points = data.get('points')
                color = data.get('color')
                if color not in ('#e24b45','#326fcb','#242b36') or not isinstance(points,list) or len(points) != 4:
                    continue
                try:
                    coords = [float(v) for v in points]
                except (ValueError, TypeError):
                    continue
                if not all(0 <= v <= 1 for v in coords):
                    continue
                last_draw = now
                stroke = {'points':[round(v,4) for v in coords], 'color':color}
                world['strokes'].append(stroke)
                if len(world['strokes']) > DRAW_LIMIT:
                    world['strokes'] = world['strokes'][-DRAW_LIMIT:]
                await send_all({'type':'draw','stroke':stroke})
            elif kind == 'clear_canvas' and now - last_home >= 2:
                last_home = now
                world['strokes'] = []
                await send_all({'type':'clear_canvas'})
            elif kind == 'avatar':
                avatar = data.get('avatar')
                if avatar is not None:
                    if not isinstance(avatar, str) or not avatar.startswith('data:image/jpeg;base64,') or len(avatar) > 33000:
                        continue
                    try:
                        raw = base64.b64decode(avatar.split(',', 1)[1], validate=True)
                    except (binascii.Error, ValueError):
                        continue
                    if not (100 <= len(raw) <= MAX_AVATAR_BYTES and raw[:3] == b'\xff\xd8\xff' and raw[-2:] == b'\xff\xd9'):
                        continue
                room[player_id]['avatar'] = avatar
                await send_all({'type': 'avatar', 'id': player_id, 'avatar': avatar})
            elif kind == 'name':
                name = data.get('name', '')
                if isinstance(name, str):
                    name = name.strip()[:16] or '参加者'
                    if authenticated_name:
                        name = authenticated_name  # registered nickname is locked to its account
                    
                    else:
                        # A guest cannot impersonate a registered resident's nickname.
                        with resident_db() as resident_con:
                            taken = resident_con.execute(
                                'SELECT 1 FROM village.residents WHERE lower(login_id)=lower(%s)',
                                (name,)
                            ).fetchone()
                        if taken:
                            name = 'ゲスト'

                    room[player_id]['name'] = name
                    await send_all({'type': 'name', 'id': player_id, 'name': name})
                    if owner_id in world['homes']:
                        world['homes'][owner_id]['name'] = name
                        await send_all({'type':'home','id':owner_id,'pos':world['homes'][owner_id]})
    finally:
        if is_team_v2:
            changed=False
            for seat_id,seat in list(world['cafe_seats'].items()):
                if seat['id']==player_id:
                    world['cafe_seats'].pop(seat_id,None);changed=True
            if changed:
                await send_all({'type':'cafe_state','seats':world['cafe_seats']})
        room.pop(player_id, None)
        if room:
            await send_all({'type': 'leave', 'id': player_id})
        else:
            ROOMS.pop(room_id, None)
            # Houses and shared drawing remain in memory while the server lives.
    return ws


# Fishing results are returned directly to the requesting browser instead of being
# piggybacked on the multiplayer websocket.  This avoids missed/dropped catch events.
_FISH_HTTP_COOLDOWNS = {}

async def fish_catch(request):
    if request.content_length is not None and request.content_length > 2048:
        raise web.HTTPRequestEntityTooLarge(max_size=2048, actual_size=request.content_length)
    if request.content_type != 'application/json':
        return web.json_response({'error':'釣りの通信形式が不正です。'},status=415)
    try:
        data = await request.json()
        if not isinstance(data,dict):raise ValueError('invalid payload')
        x,y = float(data['x']),float(data['y'])
    except (ValueError,TypeError,KeyError):
        return web.json_response({'error':'釣り場の位置情報が不正です。'},status=400)
    if not (math.isfinite(x) and math.isfinite(y) and 0<=x<=1 and 0<=y<=1):
        return web.json_response({'error':'釣り場の位置情報が不正です。'},status=400)
    xx,yy=x*WORLD_W,y*WORLD_H
    if not (7090<xx<7640 and abs(yy-1050)<135):
        return web.json_response({'error':'大桟橋の先端から釣ってください。'},status=400)
    now=time.monotonic()
    ip=request.remote or 'unknown'
    # Only a test-world cooldown; persistent account/auth verification is future work.
    last=_FISH_HTTP_COOLDOWNS.get(ip,0)
    if now-last<2.6:
        return web.json_response({'error':'もう少し時間を空けて釣ってください。'},status=429)
    _FISH_HTTP_COOLDOWNS[ip]=now
    if len(_FISH_HTTP_COOLDOWNS)>2000:
        _FISH_HTTP_COOLDOWNS.clear()
        _FISH_HTTP_COOLDOWNS[ip]=now
    if random.random()<.12:
        f=random.choice(FISH_TRASH)
        result={'kind':'trash','id':f['id'],'name':f['name']}
    else:
        # SSR ☆5 remain impossible to obtain regardless of gear in this version.
        candidates=[f for f in FISH_SPECIES if f['star']<5 and f['weight']>0]
        f=random.choices(candidates,weights=[c['weight'] for c in candidates],k=1)[0]
        result={'kind':'fish','id':f['id'],'name':f['name'],
                'size':round(random.uniform(f['min'],f['max']),1),'star':f['star']}
    try:
        saved_record = save_fish_catch(request, result)
    except Exception:
        # Never tell a signed-in resident a catch was saved if storage failed.
        return web.json_response({'error': '釣果の保存に失敗しました。再度お試しください。'}, status=503)
    if saved_record is not None:
        result['record'] = saved_record
    return web.json_response(result,headers={'Cache-Control':'no-store'})

app = web.Application()
app.router.add_get('/', index)
register_boards(app)
register_village_notices(app)
register_resident_auth(app)
register_fish(app)
register_home(app)
register_garden(app)
app.router.add_get('/health', health)
app.router.add_get('/ws', ws_handler)
app.router.add_post('/api/village/fish/catch', fish_catch)
app.router.add_static('/static/', ROOT / 'public', show_index=False)

if __name__ == '__main__':
    web.run_app(app, host='0.0.0.0', port=int(os.environ.get('PORT', '8080')))
