"""Apply the fish sync feature to the existing Online Village V2 source.

Idempotent, with strict anchors. Do not run on the production branch.
"""
from pathlib import Path

root = Path(__file__).resolve().parent

def replace_once(text, old, new, label):
    if new in text:
        print("Already patched:", label)
        return text
    count = text.count(old)
    if count != 1:
        raise RuntimeError(f"{label}: expected one anchor, found {count}. No files were written.")
    return text.replace(old, new, 1)

server_path = root / "server.py"
html_path = root / "public" / "team-v2.html"
docker_path = root / "Dockerfile"

server = server_path.read_text(encoding="utf-8")
html = html_path.read_text(encoding="utf-8")
docker = docker_path.read_text(encoding="utf-8")

server = replace_once(
    server,
    "from village_auth_api import register as register_resident_auth, db as resident_db, current_resident",
    "from village_auth_api import register as register_resident_auth, db as resident_db, current_resident\n"
    "from village_fish_api import register_fish, save_fish_catch",
    "server fish imports"
)
server = replace_once(
    server,
    "    return web.json_response(result,headers={'Cache-Control':'no-store'})",
    """    try:
        saved_record = save_fish_catch(request, result)
    except Exception:
        # Never tell a signed-in resident a catch was saved if storage failed.
        return web.json_response({'error': '釣果の保存に失敗しました。再度お試しください。'}, status=503)
    if saved_record is not None:
        result['record'] = saved_record
    return web.json_response(result,headers={'Cache-Control':'no-store'})""",
    "save server-generated fish catch"
)
server = replace_once(
    server,
    "register_resident_auth(app)\napp.router.add_get('/health', health)",
    "register_resident_auth(app)\nregister_fish(app)\napp.router.add_get('/health', health)",
    "register fish API"
)
docker = replace_once(
    docker,
    "COPY village_auth_api.py .",
    "COPY village_auth_api.py .\nCOPY village_fish_api.py .",
    "Docker copy fish API"
)

html = replace_once(
    html,
    "function fishSave(){try{localStorage.setItem(FISH_BOOK_KEY,JSON.stringify(fishBook))}catch{toast('図鑑を保存できませんでした')}}",
    """function fishSave(){
  // Guest book is device-local. Registered residents use the server only.
  if(residentSession)return;
  try{localStorage.setItem(FISH_BOOK_KEY,JSON.stringify(fishBook))}
  catch{toast('図鑑を保存できませんでした')}
}
let fishLoadSeq=0;
async function fishLoad(){
  const seq=++fishLoadSeq;
  if(!residentSession){
    try{fishBook=JSON.parse(localStorage.getItem(FISH_BOOK_KEY)||'{}')||{}}
    catch{fishBook={}}
    return;
  }
  fishBook={};
  try{
    const response=await fetch('/api/village/fish/book',{credentials:'same-origin',cache:'no-store'});
    if(!response.ok)throw Error('図鑑の読み込みに失敗しました');
    const data=await response.json();
    if(seq!==fishLoadSeq||!residentSession)return;
    fishBook=data.records&&typeof data.records==='object'?data.records:{};
  }catch(error){if(seq===fishLoadSeq)toast('🎣 '+error.message)}
}""",
    "fish local/server read"
)
html = replace_once(
    html,
    " const rec=fishBook[f.id]||{best:0,count:0};rec.count++;if(data.size)rec.best=Math.max(rec.best,Number(data.size));fishBook[f.id]=rec;fishSave();",
    """ let rec;
 if(residentSession){
   if(!data.record){toast('釣果をサーバーに保存できませんでした');return}
   rec={count:Number(data.record.count)||0,best:Number(data.record.best)||0};
 }else{
   rec=fishBook[f.id]||{best:0,count:0};
   rec.count++;if(data.size)rec.best=Math.max(rec.best,Number(data.size));
 }
 fishBook[f.id]=rec;fishSave();""",
    "fish result from server"
)
html = replace_once(
    html,
    "$('fishbook').onclick=fishBookOpen;",
    "$('fishbook').onclick=async()=>{await fishLoad();fishBookOpen()};",
    "refresh book on open"
)
html = replace_once(
    html,
    "  residentSession=resident||null;\n",
    "  residentSession=resident||null;\n  void fishLoad();\n",
    "refresh book after login/logout"
)
html = replace_once(
    html,
    "記録はこの端末に保存されます。",
    "ゲストの記録は端末内、登録住民の記録はサーバーに保存されます。",
    "book note"
)
html = replace_once(
    html,
    "画像・釣り図鑑・家具のアカウント同期は今後対応。",
    "画像・家具のアカウント同期は今後対応。",
    "profile note"
)

# Validate JS and Python via CI after applying; no mutation until all anchors validated.
server_path.write_text(server,encoding="utf-8")
html_path.write_text(html,encoding="utf-8")
docker_path.write_text(docker,encoding="utf-8")
print("PATCH SUCCESS: server.py, public/team-v2.html and Dockerfile updated.")
