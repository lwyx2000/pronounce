"""单词发音接口服务（FastAPI）。

路由：
  GET /                     内置轻量 demo 网页（输入框 + 发音 + 释义）
  GET /api/pronounce        查词：音标 + 音频URL + 中文释义（服务端按需拉取并缓存）
  GET /api/words?q=         在本地中文词库里模糊搜索（给前端做联想）
  GET /api/dicts            返回已加载的词典文件清单
  GET /audio/{file}         返回已缓存的 mp3
  GET /api/health           健康检查 + 统计

作为共用模块，也可被其他项目 import 后自行挂载 ``app``。
"""
import os
from fastapi import FastAPI, Query, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from .core import AUDIO_DIR, cached_audio_count, get_pronunciation, lookup_cache
from .vocab import TRANSLATIONS, available_dicts, size as vocab_size

app = FastAPI(title="Word Pronunciation API", version="1.0.0")


@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "cached_audio": cached_audio_count(),
        "vocab_size": vocab_size(),
        "dicts": available_dicts(),
    }


@app.get("/api/dicts")
def dicts():
    return {"dicts": available_dicts(), "vocab_size": vocab_size()}


@app.get("/api/pronounce")
def pronounce(word: str = Query(..., min_length=1), accent: str = Query("auto")):
    if accent not in ("auto", "uk", "us"):
        accent = "auto"
    res = get_pronunciation(word, prefer=accent)
    if res is None:
        raise HTTPException(status_code=400, detail="word required")
    return res


@app.get("/api/words")
def search(q: str = Query(""), limit: int = Query(30, ge=1, le=100)):
    q = q.strip().lower()
    if not q:
        return {"results": []}
    results = [
        {"word": k, "translation": v}
        for k, v in TRANSLATIONS.items() if q in k
    ][:limit]
    return {"results": results}


@app.get("/audio/{fname}")
def audio(fname: str):
    path = os.path.join(AUDIO_DIR, os.path.basename(fname))
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="not cached")
    return FileResponse(path, media_type="audio/mpeg", filename=fname)


INDEX_HTML = """<!doctype html>
<html lang="zh">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>单词发音 demo</title>
<style>
  :root{--green:#58cc02;--green-d:#46a302;--ink:#3c3c3c;--soft:#eafbe7;}
  *{box-sizing:border-box}
  body{margin:0;font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;
       background:linear-gradient(160deg,#f3fff0,#e8f6ff);min-height:100vh;color:var(--ink);
       display:flex;align-items:center;justify-content:center}
  .card{width:min(420px,92vw);background:#fff;border-radius:22px;padding:28px 24px;
        box-shadow:0 10px 30px rgba(0,0,0,.08);text-align:center}
  h1{font-size:22px;margin:0 0 4px}
  p.sub{margin:0 0 18px;color:#8a8a8a;font-size:13px}
  .row{display:flex;gap:10px}
  input{flex:1;border:2px solid #e2e8ee;border-radius:14px;padding:12px 14px;font-size:16px;outline:none}
  input:focus{border-color:var(--green)}
  button{border:none;background:var(--green);color:#fff;font-weight:800;border-radius:14px;
         padding:0 18px;font-size:15px;cursor:pointer;box-shadow:0 4px 0 var(--green-d)}
  button:active{transform:translateY(2px);box-shadow:0 2px 0 var(--green-d)}
  .result{margin-top:22px;min-height:60px}
  .word{font-size:30px;font-weight:900;display:flex;align-items:center;justify-content:center;gap:10px}
  .ph{color:#1cb0f6;font-size:18px;margin:6px 0}
  .play{border:none;background:var(--soft);color:var(--green-d);border-radius:50%;width:44px;height:44px;
        font-size:20px;cursor:pointer}
  .tr{color:#5a5a5a;font-size:15px;margin-top:4px;min-height:20px}
  .meta{color:#b0b0b0;font-size:12px;margin-top:8px}
  .err{color:#e05a5a;font-size:14px}
</style>
</head>
<body>
<div class="card">
  <h1>🔊 单词发音</h1>
  <p class="sub">输入英文单词，听真人发音 + 看中文释义</p>
  <div class="row">
    <input id="w" placeholder="如 hello / water / excuse me" onkeydown="if(event.key==='Enter')go()"/>
    <button onclick="go()">查询</button>
  </div>
  <div class="result" id="r"></div>
</div>
<script>
async function go(){
  const w=document.getElementById('w').value.trim();
  const r=document.getElementById('r');
  if(!w){return}
  r.innerHTML='<div class="meta">查询中…</div>';
  try{
    const res=await fetch('/api/pronounce?word='+encodeURIComponent(w));
    const d=await res.json();
    if(!res.ok){r.innerHTML='<div class="err">'+(d.detail||'查询失败')+'</div>';return;}
    let html='<div class="word">'+d.word;
    if(d.audio_url){html+=' <button class="play" data-u="'+d.audio_url+'" onclick="play(this.dataset.u)">▶</button>';}
    html+='</div>';
    if(d.phonetic){html+='<div class="ph">'+d.phonetic+(d.accent?(' · '+d.accent.toUpperCase()):'')+'</div>';}
    if(d.translation){html+='<div class="tr">'+d.translation+'</div>';}
    else{html+='<div class="tr" style="color:#aaa">（词库暂无中文释义）</div>';}
    html+='<div class="meta">'+(d.cached?'已缓存':'实时拉取')+(d.audio_url?' · 音频已就绪':' · 暂无音频')+'</div>';
    r.innerHTML=html;
  }catch(e){r.innerHTML='<div class="err">网络错误</div>';}
}
function play(u){new Audio(u).play();}
</script>
</body>
</html>"""


@app.get("/", response_class=HTMLResponse)
def index():
    return HTMLResponse(INDEX_HTML)
