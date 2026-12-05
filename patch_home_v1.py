"""Patch home feature into the checked development branch. Does not touch main.
Run on a checked-out feature/supabase-storage working tree.
"""
from pathlib import Path
ROOT = Path(__file__).resolve().parent


def change_once(s, old, new, label):
    if new in s:
        print('Already patched:', label)
        return s
    c = s.count(old)
    if c != 1:
        raise RuntimeError(f'{label}: expected one anchor, found {c}; no files changed')
    return s.replace(old, new, 1)

serverpath = ROOT / 'server.py'
dockerpath = ROOT / 'Dockerfile'
htmlpath = ROOT / 'public' / 'team-v2.html'
server = serverpath.read_text(encoding='utf-8')
docker = dockerpath.read_text(encoding='utf-8')
html = htmlpath.read_text(encoding='utf-8')
addon = (ROOT / 'myhome_v1_snippet.html').read_text(encoding='utf-8')
server = change_once(server, 'from village_fish_api import register_fish, save_fish_catch',
    'from village_fish_api import register_fish, save_fish_catch\nfrom village_home_api import register_home', 'home API import')
server = change_once(server, 'register_fish(app)\napp.router.add_get',
    'register_fish(app)\nregister_home(app)\napp.router.add_get', 'register home API')
docker = change_once(docker, 'COPY village_fish_api.py .',
    'COPY village_fish_api.py .\nCOPY village_home_api.py .', 'docker home copy')
html = change_once(html, '  residentSession=resident||null;\n  void fishLoad();',
    "  residentSession=resident||null;\n  window.dispatchEvent(new CustomEvent('village-resident-changed',{detail:{resident:residentSession}}));\n  void fishLoad();", 'resident event')
html = change_once(html, '<script>\n/* Mobile UI controller (no changes to shared chat, map, board or websocket logic). */',
    addon + '\n<script>\n/* Mobile UI controller (no changes to shared chat, map, board or websocket logic). */', 'my home UI')
# This must happen only after every required anchor was validated.
serverpath.write_text(server, encoding='utf-8')
dockerpath.write_text(docker, encoding='utf-8')
htmlpath.write_text(html, encoding='utf-8')
print('HOME V1 PATCH APPLIED: server.py, Dockerfile, public/team-v2.html')
