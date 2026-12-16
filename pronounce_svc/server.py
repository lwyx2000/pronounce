"""单词发音接口服务（FastAPI）。

路由：
  GET /                     内置轻量 demo/说明网页（功能介绍 + 接口说明 + 发音试用）
  GET /api/pronounce        查词：音标 + 音频URL + 中文释义（服务端按需拉取并缓存）
  GET /api/words?q=         在本地中文词库里模糊搜索（给前端做联想）
  GET /api/dicts            返回已加载的词典文件清单
  GET /audio/{file}         返回已缓存的 mp3
  GET /api/health           健康检查 + 统计
  GET /api/asr/status       ASR 模型是否可用（跟读评分）
  POST /api/asr/transcribe  语音识别 + 跟读评分（PCM16 base64 + target）

作为共用模块，也可被其他项目 import 后自行挂载 ``app``。
"""
import os
from fastapi import FastAPI, Query, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel

from . import asr as asr_mod
from .core import AUDIO_DIR, cached_audio_count, get_pronunciation, lookup_cache
from .vocab import TRANSLATIONS, available_dicts, size as vocab_size

app = FastAPI(title="Word Pronunciation API", version="1.2.0")

# 启动时预热 ASR 模型（失败不影响服务启动，仅让 /api/asr/status 报不可用）
asr_mod.warmup()


@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "cached_audio": cached_audio_count(),
        "vocab_size": vocab_size(),
        "dicts": available_dicts(),
        "asr": asr_mod.asr_available(),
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


# ---------- 跟读评分（ASR） ----------
class TranscribeRequest(BaseModel):
    audio: str          # base64 编码的 PCM16 (16kHz 单声道 little-endian)
    sample_rate: int = 16000
    target: str = ""    # 标准文本；给了就做词级评分，否则只返回识别文本


@app.get("/api/asr/status")
def asr_status():
    return asr_mod.asr_available()


@app.post("/api/asr/transcribe")
def asr_transcribe(req: TranscribeRequest):
    if not req.audio:
        raise HTTPException(status_code=400, detail="audio required")
    if len(req.audio) > 8_000_000:
        raise HTTPException(status_code=400, detail="audio too long")
    if req.sample_rate != 16000:
        raise HTTPException(status_code=400, detail="sample_rate must be 16000")
    if len(req.target) > 6000:
        raise HTTPException(status_code=400, detail="target too long")
    try:
        return asr_mod.transcribe(req.audio, req.sample_rate, req.target)
    except (ValueError, RuntimeError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"asr failed: {e}")


INDEX_HTML = """<!doctype html>
<html lang="zh">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>单词发音共用模块 · 使用说明</title>
<style>
  :root{--green:#58cc02;--green-d:#46a302;--ink:#3c3c3c;--soft:#eafbe7;--line:#e6eef2;--blue:#1cb0f6}
  *{box-sizing:border-box}
  body{margin:0;font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;
       background:linear-gradient(160deg,#f3fff0,#e8f6ff);min-height:100vh;color:var(--ink);padding:24px 12px}
  .wrap{width:min(820px,96vw);margin:0 auto}
  header{text-align:center;margin-bottom:18px}
  h1{font-size:24px;margin:0 0 4px}
  p.sub{margin:0;color:#8a8a8a;font-size:13px}
  .tabs{display:flex;gap:8px;margin:0 0 14px;justify-content:center}
  .tab{border:2px solid var(--line);background:#fff;color:#7a7a7a;font-weight:800;border-radius:14px;
       padding:10px 22px;font-size:15px;cursor:pointer}
  .tab.active{background:var(--green);border-color:var(--green);color:#fff;box-shadow:0 4px 0 var(--green-d)}
  .panel[hidden]{display:none}
  .card{background:#fff;border-radius:18px;padding:20px 22px;margin-bottom:14px;box-shadow:0 6px 18px rgba(0,0,0,.06)}
  h2{font-size:17px;margin:0 0 12px;display:flex;align-items:center;gap:8px}
  .features{margin:0;padding-left:20px;line-height:1.9;font-size:14px;color:#555}
  .hint{font-size:12px;color:#9a9a9a;margin:-4px 0 12px}
  .dict-groups{display:flex;flex-direction:column;gap:12px}
  .g-title{font-size:13px;font-weight:800;color:var(--green-d);margin-bottom:6px}
  .chips{display:flex;flex-wrap:wrap;gap:6px}
  .chip{background:var(--soft);color:#3a7d12;border-radius:10px;padding:5px 10px;font-size:12px}
  .row{display:flex;gap:10px}
  input,select{flex:1;border:2px solid #e2e8ee;border-radius:14px;padding:12px 14px;font-size:16px;outline:none;min-width:0;background:#fff}
  input:focus,select:focus{border-color:var(--green)}
  .go{border:none;background:var(--green);color:#fff;font-weight:800;border-radius:14px;
      padding:0 20px;font-size:15px;cursor:pointer;box-shadow:0 4px 0 var(--green-d);white-space:nowrap}
  .go:active{transform:translateY(2px);box-shadow:0 2px 0 var(--green-d)}
  .result{margin-top:16px;min-height:40px}
  .word{font-size:28px;font-weight:900;display:flex;align-items:center;justify-content:center;gap:10px}
  .ph{color:var(--blue);font-size:17px;margin:5px 0}
  .play{border:none;background:var(--soft);color:var(--green-d);border-radius:50%;width:40px;height:40px;font-size:18px;cursor:pointer}
  .tr{color:#5a5a5a;font-size:14px;margin-top:4px;min-height:18px}
  .meta{color:#b0b0b0;font-size:12px;margin-top:8px}
  .err{color:#e05a5a;font-size:14px}
  .table-wrap{overflow-x:auto}
  table{border-collapse:collapse;width:100%;font-size:13px}
  th,td{border-bottom:1px solid var(--line);padding:9px 8px;text-align:left;vertical-align:top}
  th{color:#8a8a8a;font-weight:800}
  code{background:#f3f6f8;border-radius:6px;padding:2px 6px;font-size:12px;color:#c7254e}
  pre{background:#1f2430;color:#d8dee9;border-radius:12px;padding:14px;font-size:12px;overflow:auto;max-height:260px;min-height:40px;margin:12px 0 0}
  @media(max-width:520px){.row{flex-wrap:wrap}.go{width:100%;padding:12px}}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>🔊 单词发音共用模块</h1>
    <p class="sub">音标 + 真人发音 + 中文释义 · 可被其它项目共用的 FastAPI 服务 / Python 库</p>
  </header>

  <div class="tabs">
    <button class="tab active" data-tab="intro" onclick="switchTab('intro')">功能介绍</button>
    <button class="tab" data-tab="api" onclick="switchTab('api')">接口使用说明</button>
  </div>

  <!-- 功能介绍 -->
  <section class="panel" id="panel-intro">
    <div class="card">
      <h2>能做什么</h2>
      <ul class="features">
        <li><b>离线释义 + 音标</b>：内置多套主流词库，无需联网即可返回中文释义与音标</li>
        <li><b>真人发音</b>：音标优先 dictionaryapi.dev 原生录音，失败自动回退有道 TTS</li>
        <li><b>音频缓存</b>：SQLite 持久化已拉取音频，断点续传，避免重复请求</li>
        <li><b>跟读评分</b>：集成 ASR，可做词级发音评分（<code>/api/asr/transcribe</code>）</li>
        <li><b>可被共用</b>：<code>pip install -e .</code> 后 import 即用，或独立起服务供多项目调用</li>
      </ul>
    </div>
    <div class="card">
      <h2>内置词库 <span id="dictCount" style="font-size:12px;color:#9a9a9a;font-weight:400"></span></h2>
      <p class="hint">自动扫描 pronounce_svc/dicts/，新增词库重启服务即生效，所有项目共用同一份释义与音标。</p>
      <div id="dictGroups" class="dict-groups">词库清单加载中…</div>
    </div>
    <div class="card">
      <h2>在线试用</h2>
      <div class="row">
        <input id="w" placeholder="输入英文单词，如 hello / water" onkeydown="if(event.key==='Enter')go()"/>
        <button class="go" onclick="go()">查询</button>
      </div>
      <div class="result" id="r"></div>
    </div>
  </section>

  <!-- 接口使用说明 -->
  <section class="panel" id="panel-api" hidden>
    <div class="card">
      <h2>API 接口</h2>
      <div class="table-wrap">
        <table>
          <thead><tr><th>方法</th><th>路径</th><th>参数</th><th>说明</th></tr></thead>
          <tbody>
            <tr><td>GET</td><td><code>/api/pronounce</code></td><td>word, accent=auto</td><td>音标 + 音频URL + 中文释义；accent 取 auto/uk/us</td></tr>
            <tr><td>GET</td><td><code>/api/words</code></td><td>q, limit=30</td><td>本地词库模糊搜索（前端联想），limit 1~100</td></tr>
            <tr><td>GET</td><td><code>/api/dicts</code></td><td>—</td><td>已加载词库清单 + 去重释义总词数</td></tr>
            <tr><td>GET</td><td><code>/audio/{file}</code></td><td>—</td><td>已缓存的 mp3 音频文件</td></tr>
            <tr><td>GET</td><td><code>/api/health</code></td><td>—</td><td>健康检查 + 统计（缓存数/词数/词库/ASR）</td></tr>
            <tr><td>GET</td><td><code>/api/asr/status</code></td><td>—</td><td>跟读评分模型是否可用</td></tr>
            <tr><td>POST</td><td><code>/api/asr/transcribe</code></td><td>audio, sample_rate, target</td><td>语音识别 + 跟读评分；audio 为 base64 PCM16(16k 单声道)</td></tr>
          </tbody>
        </table>
      </div>
    </div>
    <div class="card">
      <h2>在线调试</h2>
      <p class="hint">选一个 GET 接口填参数即可请求，结果直接显示；POST 跟读评分请用代码调用。</p>
      <div class="row" style="margin-bottom:10px">
        <select id="apiSel" onchange="onApiChange()">
          <option value="/api/pronounce">/api/pronounce · 查词</option>
          <option value="/api/words">/api/words · 词库搜索</option>
          <option value="/api/dicts">/api/dicts · 词库清单</option>
          <option value="/api/health">/api/health · 健康检查</option>
          <option value="/api/asr/status">/api/asr/status · ASR 状态</option>
        </select>
      </div>
      <div class="row">
        <div id="apiParamWrap" style="flex:1"><input id="apiParam" placeholder="如 hello"/></div>
        <button class="go" onclick="apiTry()">发送请求</button>
      </div>
      <pre id="apiOut">结果将显示在这里…</pre>
    </div>
  </section>
</div>
<script>
function switchTab(name){
  document.querySelectorAll('.tab').forEach(function(b){b.classList.toggle('active',b.dataset.tab===name)});
  document.getElementById('panel-intro').hidden=(name!=='intro');
  document.getElementById('panel-api').hidden=(name!=='api');
}

var API_MAP={
  '/api/pronounce':{param:'word',ph:'如 hello'},
  '/api/words':{param:'q',ph:'如 wat'},
  '/api/dicts':{param:null},
  '/api/health':{param:null},
  '/api/asr/status':{param:null}
};
function onApiChange(){
  var opt=API_MAP[document.getElementById('apiSel').value];
  var wrap=document.getElementById('apiParamWrap');
  wrap.style.display=opt.param?'':'none';
  if(opt.param)document.getElementById('apiParam').placeholder=opt.ph||opt.param;
}
async function apiTry(){
  var url=document.getElementById('apiSel').value;
  var opt=API_MAP[url];
  if(opt.param)url+='?'+opt.param+'='+encodeURIComponent(document.getElementById('apiParam').value.trim());
  var out=document.getElementById('apiOut');out.textContent='请求中…';
  try{
    var r=await fetch(url),t=await r.text(),pretty=t;
    try{pretty=JSON.stringify(JSON.parse(t),null,2)}catch(e){}
    out.textContent='HTTP '+r.status+'\\n'+pretty;
  }catch(e){out.textContent='网络错误'}
}

function dictLabel(n){
  var map={
    'CET4_T.json':'CET-4 四级','CET6_T.json':'CET-6 六级','KaoYan_2024.json':'考研词汇',
    'Categorized_TOEFL_Vocabulary_by_Zhanghongyan.json':'托福 TOEFL','IELTSVocabularyBible.json':'雅思 IELTS',
    'GRE-computer-based-test.json':'GRE 机考','GRE3000_3_T.json':'GRE 3000','GMAT_3_T.json':'GMAT',
    '4000_Essential_English_Words-meaning.json':'4000 核心词','3000_ClassRoom_English_Words.json':'3000 课堂词',
    'Merriam_Webster_sVocabularyBuilder.json':'韦氏词根词缀','ZhongKaoHeXin.json':'中考核心词',
    'GaoKao_3500.json':'高考 3500 词','GaoKaoZhenTiHeXinGaoPin.json':'高考真题高频',
    'ket2021.json':'KET（剑桥）','pet-vacabulary-list-2024.json':'PET（剑桥）',
    'Cambridge_JOIN_IN.json':'剑桥 JOIN IN','Common-Phrases-FCE-Unofficial.json':'FCE 常用短语',
    'PETS_3.json':'公共英语三级 PETS-3','PETS3-2023.json':'PETS-3（2023）','xgn_study.json':'新概念课程词库',
    'ChuZhongluan_2_T.json':'初中词汇（乱序）'
  };
  if(map[n])return map[n];
  var m;
  if(/PEPXiaoXue/.test(n)){m=n.match(/(\\d)_(\\d)/);return '人教PEP小学 '+(m?m[1]+'-'+m[2]:'')}
  if(/PEP_SL_XiaoXue/.test(n)){m=n.match(/(\\d)_(\\d)/);return '人教SL小学 '+(m?m[1]+'-'+m[2]:'')}
  if(/PEPGaoZhong/.test(n)){m=n.match(/_(\\d+)_T/);return '人教PEP高中 第'+(m?m[1]:'')+'册'}
  if(/PEPChuZhong/.test(n))return '人教PEP初中 '+n.replace(/PEPChuZhong|_T|\\.json/g,'');
  if(/WaiYanSheChuZhong/.test(n))return '外研社初中 '+n.replace(/WaiYanSheChuZhong|_T|\\.json/g,'');
  return n.replace('\\.json','').replace('.json','');
}
function groupOf(n){
  if(/XiaoXue/i.test(n))return '小学';
  if(/ZhongKao|ChuZhong/.test(n))return '中考 / 初中';
  if(/GaoKao|GaoZhong/.test(n))return '高考 / 高中';
  if(/ket|Cambridge|FCE/i.test(n)||(/pet/i.test(n)&&!/PETS/i.test(n)))return '剑桥 KET / PET';
  if(/CET4|CET6|KaoYan|考研/.test(n))return '四六级 / 考研';
  if(/TOEFL|IELTS|GRE|GMAT|Merriam|4000|3000/.test(n))return '出国考试 / 进阶';
  return '课程 / 其他';
}
async function loadDicts(){
  var box=document.getElementById('dictGroups');
  try{
    var d=await (await fetch('/api/dicts')).json();
    document.getElementById('dictCount').textContent='（'+d.dicts.length+' 套 · '+d.vocab_size.toLocaleString()+' 词）';
    var groups={};
    d.dicts.forEach(function(n){var g=groupOf(n);(groups[g]=groups[g]||[]).push(n)});
    var order=['小学','中考 / 初中','高考 / 高中','剑桥 KET / PET','四六级 / 考研','出国考试 / 进阶','课程 / 其他'];
    var keys=order.filter(function(k){return groups[k]}).concat(Object.keys(groups).filter(function(k){return order.indexOf(k)<0}));
    box.innerHTML=keys.map(function(g){
      return '<div class="g-title">'+g+' · '+groups[g].length+' 套</div><div class="chips">'+
        groups[g].map(function(n){return '<span class="chip">'+dictLabel(n)+'</span>'}).join('')+'</div>';
    }).join('');
  }catch(e){box.innerHTML='<div class="err">词库清单加载失败</div>'}
}

async function go(){
  var w=document.getElementById('w').value.trim();
  var r=document.getElementById('r');
  if(!w)return;
  r.innerHTML='<div class="meta">查询中…</div>';
  try{
    var res=await fetch('/api/pronounce?word='+encodeURIComponent(w));
    var d=await res.json();
    if(!res.ok){r.innerHTML='<div class="err">'+(d.detail||'查询失败')+'</div>';return;}
    var html='<div class="word">'+d.word;
    if(d.audio_url){html+=' <button class="play" data-u="'+d.audio_url+'" onclick="play(this.dataset.u)">▶</button>';}
    html+='</div>';
    if(d.phonetic){html+='<div class="ph">'+d.phonetic+(d.accent?(' · '+d.accent.toUpperCase()):'')+'</div>';}
    if(d.translation){html+='<div class="tr">'+d.translation+'</div>';}
    else{html+='<div class="tr" style="color:#aaa">（词库暂无中文释义）</div>';}
    html+='<div class="meta">'+(d.cached?'已缓存':'实时拉取')+(d.audio_url?' · 音频已就绪':' · 暂无音频')+'</div>';
    r.innerHTML=html;
  }catch(e){r.innerHTML='<div class="err">网络错误</div>'}
}
function play(u){new Audio(u).play();}

switchTab('intro');loadDicts();
</script>
</body>
</html>"""


@app.get("/", response_class=HTMLResponse)
def index():
    return HTMLResponse(INDEX_HTML)
