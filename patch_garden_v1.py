"""Patch My Garden V1 into feature/supabase-storage only. Idempotent and cautious."""
from pathlib import Path
ROOT = Path(__file__).resolve().parent


def change_once(content, old, new, name):
    if new in content:
        print('Already patched:', name)
        return content
    if content.count(old) != 1:
        raise RuntimeError(f'{name}: expected anchor once; found {content.count(old)}. Nothing written.')
    return content.replace(old, new, 1)

s_path, d_path, h_path = ROOT/'server.py', ROOT/'Dockerfile', ROOT/'public/team-v2.html'
s, d, h = [p.read_text(encoding='utf-8') for p in (s_path, d_path, h_path)]
addon = (ROOT/'garden_v1_snippet.html').read_text(encoding='utf-8')
s = change_once(s, 'from village_home_api import register_home', 'from village_home_api import register_home\nfrom village_garden_api import register_garden', 'garden API import')
s = change_once(s, 'register_home(app)\napp.router.add_get', 'register_home(app)\nregister_garden(app)\napp.router.add_get', 'garden API register')
d = change_once(d, 'COPY village_home_api.py .', 'COPY village_home_api.py .\nCOPY village_garden_api.py .', 'docker copy')
h = change_once(h, '<script>\n/* Mobile UI controller (no changes to shared chat, map, board or websocket logic). */', addon+'\n<script>\n/* Mobile UI controller (no changes to shared chat, map, board or websocket logic). */', 'garden UI')
for p, v in [(s_path,s),(d_path,d),(h_path,h)]:
    p.write_text(v, encoding='utf-8')
print('MY GARDEN V1 PATCH APPLIED')
