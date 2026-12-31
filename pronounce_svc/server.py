"""单词发音接口服务（FastAPI）。

路由：
  GET /                         内置轻量 demo/说明网页（功能介绍 + 接口说明 + 发音试用）
  GET /api/pronounce            查词：双音标 + 双音URL + 插画 + 例句朗读与文本 + 中文/英英释义
  GET /api/examples/index       全量例句/短语 pk -> 国内难度档位映射（前端缓存后按需取）
  GET /api/examples/stats       各难度档位/来源/类型分布
  GET /api/examples             按国内难度档位分页筛选例句/短语
  GET /api/examples/{pk}        按主键取例句/短语发音与对应文本
  GET /api/words?q=             词库模糊搜索（Redis 前缀索引，给前端做联想）
  GET /api/dicts                词库清单
  GET /api/dicts/{name}/entries 按词库分页取词/短语（区分 entry_type）
  GET /media/{path}             媒体静态文件（音频 / 插画 / 例句音频）
  GET /audio/{file}             兼容旧路由：按文件名反查媒体相对路径
  GET /api/health               健康检查 + 统计
  GET /api/asr/status           ASR 模型是否可用（跟读评分）
  POST /api/asr/transcribe      语音识别 + 跟读评分（PCM16 base64 + target）

作为共用模块，也可被其他项目 import 后自行挂载 ``app``。
"""
import os
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from fastapi import FastAPI, Query, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import asr as asr_mod
from . import lexicon as lx
from .core import MEDIA_DIR, cached_audio_count, get_pronunciation

app = FastAPI(title="Word Pronunciation API", version="2.0.0")

# 最近 100 次查词记录（仅内存，服务重启即清空；不影响业务数据）
RECENT_MAX = 100
RECENT_LOCK = threading.Lock()
RECENT_CALLS = deque(maxlen=RECENT_MAX)


def _audio_source(audio_url):
    """把音频路径翻译成普通人看得懂的来源。"""
    if not audio_url:
        return "none"
    u = audio_url.lower()
    if "/youdao/" in u:
        return "youdao"
    if "/openlearner/" in u or "/wordatlas/" in u or "/legacy/" in u:
        return "own"
    return "own"


def _record_call(word, accent, force, status, res, ms, error=None):
    item = {
        "time": datetime.now(timezone(timedelta(hours=8))).strftime("%H:%M:%S"),
        "word": word,
        "status": status,
        "ms": round(ms, 1),
        "source": _audio_source(res.get("audio_url")) if res else "error",
        "request": "/api/pronounce?word=" + word
                   + "&accent=" + accent
                   + ("&force=true" if force is True else ""),
        "response": res,
        "error": error,
    }
    with RECENT_LOCK:
        RECENT_CALLS.append(item)


@app.get("/api/recent")
def recent_calls():
    with RECENT_LOCK:
        items = list(reversed(RECENT_CALLS))
    return {"items": items, "max": RECENT_MAX}

# 启动时把 MySQL 词库全量加载到 Redis（失败时自动降级，服务仍可用）
lx.init()
# 启动时预热 ASR 模型（失败不影响服务启动，仅让 /api/asr/status 报不可用）
asr_mod.warmup()

app.mount("/media", StaticFiles(directory=MEDIA_DIR), name="media")


@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "cached_audio": cached_audio_count(),
        "vocab_size": lx.word_count(),
        "dicts": lx.available_dicts(),
        "asr": asr_mod.asr_available(),
        "mysql": lx.mysql_ready(),
        "redis": lx.redis_ready(),
    }


@app.get("/api/dicts")
def dicts():
    return {"dicts": lx.available_dicts(), "vocab_size": lx.word_count()}


@app.get("/api/pronounce")
def pronounce(word: str = Query(..., min_length=1), accent: str = Query("auto"),
              force: bool = Query(False)):
    t0 = time.monotonic()
    if accent not in ("auto", "uk", "us"):
        accent = "auto"
    try:
        res = get_pronunciation(word, prefer=accent, force=force)
    except Exception as e:  # noqa: BLE001
        _record_call(word, accent, force, 500, None, (time.monotonic() - t0) * 1000, str(e))
        raise
    ms = (time.monotonic() - t0) * 1000
    if res is None:
        _record_call(word, accent, force, 400, None, ms, "只支持英文单词或短语")
        raise HTTPException(status_code=400, detail="word required")
    _record_call(word, accent, force, 200, res, ms)
    return res


# ---------- 例句 / 短语发音（按难度档位） ----------
BANDS = ["入门", "初中", "高中", "四级", "六级", "进阶"]
CEFR_LEVELS = ["A1", "A2", "B1", "B2", "C1", "C2"]
SOURCES = ["wordatlas", "openlearner", "idiom"]


def _example_payload(e, accent="auto"):
    """把 example 行转成前端可直接播放的接口响应。"""
    uk = lx.get_audio_rel(e.get("uk_audio_id"))
    us = lx.get_audio_rel(e.get("us_audio_id"))
    if accent == "uk":
        audio_url = f"/media/{uk}" if uk else (f"/media/{us}" if us else None)
    elif accent == "us":
        audio_url = f"/media/{us}" if us else (f"/media/{uk}" if uk else None)
    else:
        audio_url = f"/media/{uk or us}" if (uk or us) else None
    return {
        "pk": e["pk"],
        "kind": e.get("kind"),
        "source": e.get("source"),
        "text_en": e.get("text_en"),
        "text_zh": e.get("text_zh") or None,
        "example_en": e.get("example_en") or None,
        "example_zh": e.get("example_zh") or None,
        "band": e.get("band"),
        "band_rank": e.get("band_rank"),
        "cefr": e.get("cefr") or None,
        "cefr_rank": e.get("cefr_rank") or 0,
        "cefr_source": e.get("cefr_source") or None,
        "headword_cefr": e.get("headword_cefr") or None,
        "audio_url": audio_url,
        "uk_audio_url": f"/media/{uk}" if uk else None,
        "us_audio_url": f"/media/{us}" if us else None,
    }


@app.get("/api/examples/index")
def examples_index():
    return {
        "bands": BANDS,
        "cefr_levels": CEFR_LEVELS,
        "sources": SOURCES,
        "total": lx.example_count(),
        "index": lx.examples_index(),
    }


@app.get("/api/examples/stats")
def examples_stats():
    return lx.examples_stats()


@app.get("/api/examples")
def examples_list(band: str = Query(""), cefr: str = Query(""), source: str = Query(""),
                  kind: str = Query(""), min_rank: int = Query(1, ge=1, le=6),
                  max_rank: int = Query(6, ge=1, le=6),
                  min_cefr_rank: int = Query(1, ge=1, le=6),
                  max_cefr_rank: int = Query(6, ge=1, le=6),
                  offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=500)):
    bands = {b.strip() for b in band.split(",") if b.strip()} or None
    cefrs = {c.strip().upper() for c in cefr.split(",") if c.strip()} or None
    sources = {s.strip() for s in source.split(",") if s.strip()} or None
    kinds = {k.strip() for k in kind.split(",") if k.strip()} or None
    total, rows = lx.list_examples(bands=bands, sources=sources, kinds=kinds,
                                   min_rank=min_rank, max_rank=max_rank,
                                   cefrs=cefrs, min_cefr_rank=min_cefr_rank,
                                   max_cefr_rank=max_cefr_rank,
                                   offset=offset, limit=limit)
    return {"total": total, "offset": offset, "limit": limit,
            "items": [_example_payload(e) for e in rows]}


@app.get("/api/examples/{pk}")
def example_detail(pk: str, accent: str = Query("auto")):
    if accent not in ("auto", "uk", "us"):
        accent = "auto"
    e = lx.get_example(pk)
    if not e:
        raise HTTPException(status_code=404, detail="example not found")
    return _example_payload(e, accent)


@app.get("/api/words")
def search(q: str = Query(""), limit: int = Query(30, ge=1, le=100)):
    q = q.strip().lower()
    if not q:
        return {"results": []}
    return {"results": lx.search(q, limit)}


@app.get("/api/dicts/{name}/entries")
def dict_entries(name: str, kind: str = Query("all"), offset: int = Query(0, ge=0),
                 limit: int = Query(50, ge=1, le=200)):
    if kind not in ("all", "word", "phrase"):
        kind = "all"
    data = lx.dict_entries(name, kind, offset, limit)
    if data is None:
        raise HTTPException(status_code=404, detail="dict not found")
    out = []
    for e in data["entries"]:
        img = lx.get_image_rel(e["image_id"]) if e["image_id"] else None
        uk = lx.get_audio_rel(e["uk_audio_id"]) if e["uk_audio_id"] else None
        us = lx.get_audio_rel(e["us_audio_id"]) if e["us_audio_id"] else None
        out.append({
            "type": e["entry_type"],
            "id": e["entry_id"],
            "word": e["term"],
            "meaning": e["meaning"],
            "uk_phonetic": e["uk_phonetic"] or None,
            "us_phonetic": e["us_phonetic"] or None,
            "image_url": "/media/" + img if img else None,
            "uk_audio_url": "/media/" + uk if uk else None,
            "us_audio_url": "/media/" + us if us else None,
        })
    data["entries"] = out
    return data


@app.get("/audio/{fname}")
def audio(fname: str):
    rel = lx.find_audio_by_filename(fname)
    if rel:
        path = os.path.join(MEDIA_DIR, rel)
        if os.path.isfile(path):
            return FileResponse(path, media_type="audio/mpeg", filename=os.path.basename(fname))
    raise HTTPException(status_code=404, detail="not cached")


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
  .play{border:none;background:var(--soft);color:var(--green-d);border-radius:20px;min-width:40px;height:36px;padding:0 10px;font-size:13px;font-weight:800;cursor:pointer;margin:0 3px}
  .tr{color:#5a5a5a;font-size:14px;margin-top:4px;min-height:18px}
  .meta{color:#b0b0b0;font-size:12px;margin-top:8px}
  .err{color:#e05a5a;font-size:14px}
  .table-wrap{overflow-x:auto}
  table{border-collapse:collapse;width:100%;font-size:13px}
  th,td{border-bottom:1px solid var(--line);padding:9px 8px;text-align:left;vertical-align:top}
  th{color:#8a8a8a;font-weight:800}
  code{background:#f3f6f8;border-radius:6px;padding:2px 6px;font-size:12px;color:#c7254e}
  pre{background:#1f2430;color:#d8dee9;border-radius:12px;padding:14px;font-size:12px;overflow:auto;max-height:260px;min-height:40px;margin:12px 0 0}
  .source-help{background:#fffbe9;border:1px solid #f5e6b8;border-radius:12px;padding:10px 13px;font-size:12px;color:#7a6420;line-height:1.75;margin-bottom:12px}
  .stats{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin-bottom:12px}
  .stat{background:var(--soft);border-radius:12px;padding:10px 6px;text-align:center}
  .stat b{display:block;font-size:20px;color:var(--green-d)}
  .stat span{font-size:11px;color:#7a8a72}
  .filters{display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin-bottom:12px}
  .fchip{border:1px solid var(--line);background:#fff;border-radius:18px;padding:5px 12px;font-size:12px;cursor:pointer;color:#666;font-weight:700}
  .fchip.on{background:var(--green);color:#fff;border-color:var(--green)}
  .call{background:#fbfdfb;border:1px solid var(--line);border-radius:14px;padding:12px 14px;margin-bottom:9px}
  .call-top{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
  .call-time{font-size:11px;color:#a0a0a0;width:56px}
  .call-word{font-size:18px;font-weight:900}
  .call-tr{font-size:13px;color:#666;flex:1;min-width:70px}
  .tag{border-radius:10px;padding:3px 9px;font-size:11px;font-weight:800;white-space:nowrap}
  .tag.own{background:#e6f9e0;color:#3d8b12}
  .tag.youdao{background:#fff2dc;color:#b36b00}
  .tag.none{background:#f0f2f4;color:#888}
  .tag.err{background:#ffeaea;color:#d64545}
  .call-sub{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-top:7px;font-size:12px;color:#8a8a8a}
  .call-sub .ph{font-size:13px;margin:0}
  .detail-btn{border:none;background:none;color:var(--blue);font-size:12px;cursor:pointer;padding:0 2px;font-weight:700}
  .call-detail{margin-top:9px;padding-top:9px;border-top:1px dashed var(--line);font-size:12px;color:#666;word-break:break-all;line-height:1.7}
  .call-detail pre{margin:6px 0 0;max-height:180px}
  @media(max-width:520px){.row{flex-wrap:wrap}.go{width:100%;padding:12px}.stats{grid-template-columns:repeat(2,1fr)}.call-time{width:auto}}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>🔊 单词发音共用模块</h1>
    <p class="sub">MySQL + Redis 词库 · 英美双音 + 插画 + 例句朗读 + 跟读评分 · 可供多项目共用</p>
  </header>

  <div class="tabs">
    <button class="tab active" data-tab="intro" onclick="switchTab('intro')">功能介绍</button>
    <button class="tab" data-tab="api" onclick="switchTab('api')">接口使用说明</button>
    <button class="tab" data-tab="recent" onclick="switchTab('recent')">最近调用</button>
  </div>

  <!-- 功能介绍 -->
  <section class="panel" id="panel-intro">
    <div class="card">
      <h2>能做什么</h2>
      <ul class="features">
        <li><b>MySQL + Redis 词库</b>：单词/短语/词库关系入库，启动时全量灌 Redis；释义与英美双音标离线可用</li>
        <li><b>英美双音 + 插画 + 例句朗读</b>：优先开源 ElevenLabs 音频与插画，缺失时按需请求有道 TTS 并落盘</li>
        <li><b>媒体外置</b>：音频与插画存于容器外宿主目录，库内只存相对路径，替换音源只需改外键</li>
        <li><b>跟读评分</b>：集成 ASR，可做词级发音评分（<code>/api/asr/transcribe</code>）</li>
        <li><b>可被共用</b>：<code>pip install -e .</code> 后 import 即用，或独立起服务供多项目调用</li>
      </ul>
    </div>
    <div class="card">
      <h2>内置词库 <span id="dictCount" style="font-size:12px;color:#9a9a9a;font-weight:400"></span></h2>
      <p class="hint">词库归属存于 MySQL <code>pronounce_svc</code> 库并启动加载 Redis，单词与短语复用同一底层词表。</p>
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
            <tr><td>GET</td><td><code>/api/pronounce</code></td><td>word, accent=auto, force=false</td><td>双音标 + 英美音频URL + 插画 + 例句朗读URL与中英文本 + 中文释义 + 英英释义（en_definition）；force=true 强制重拉对应口音（不覆盖旧文件）</td></tr>
            <tr><td>GET</td><td><code>/api/examples/index</code></td><td>—</td><td>全部例句/短语 pk 与国内档位 + CEFR 映射，前端缓存后按难度自选</td></tr>
            <tr><td>GET</td><td><code>/api/examples/stats</code></td><td>—</td><td>各难度档位、CEFR、来源、类型分布统计</td></tr>
            <tr><td>GET</td><td><code>/api/examples</code></td><td>band, cefr, source, kind, min_rank, max_rank, min_cefr_rank, max_cefr_rank, offset, limit</td><td>按国内档位或 CEFR 分页取例句/短语（含发音URL与中英文本），limit 上限 500</td></tr>
            <tr><td>GET</td><td><code>/api/examples/{pk}</code></td><td>pk, accent=auto|uk|us</td><td>按主键返回例句/短语发音与对应文本（pk 见 /api/examples/index）</td></tr>
            <tr><td>GET</td><td><code>/api/words</code></td><td>q, limit=30</td><td>模糊搜索（Redis 前缀索引），limit 1~100</td></tr>
            <tr><td>GET</td><td><code>/api/dicts</code></td><td>—</td><td>词库清单 + 单词总数</td></tr>
            <tr><td>GET</td><td><code>/api/dicts/{name}/entries</code></td><td>kind=all|word|phrase, offset=0, limit=50</td><td>按词库分页取词/短语，返回词义、双音标与媒体URL</td></tr>
            <tr><td>GET</td><td><code>/media/{path}</code></td><td>—</td><td>媒体静态文件（音频 / 插画 / 例句音频）</td></tr>
            <tr><td>GET</td><td><code>/audio/{file}</code></td><td>—</td><td>兼容旧路由：按文件名反查已缓存 mp3</td></tr>
            <tr><td>GET</td><td><code>/api/health</code></td><td>—</td><td>健康检查 + 统计（缓存数/词数/词库/ASR/MySQL/Redis）</td></tr>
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
          <option value="/api/examples/index">/api/examples/index · 例句难度索引</option>
          <option value="/api/examples/stats">/api/examples/stats · 例句分布</option>
          <option value="/api/examples">/api/examples · 按档位取例句</option>
          <option value="/api/examples/{pk}">/api/examples/{pk} · 按主键取发音</option>
          <option value="/api/words">/api/words · 词库搜索</option>
          <option value="/api/dicts">/api/dicts · 词库清单</option>
          <option value="/api/dicts/{name}/entries">/api/dicts/{name}/entries · 按词库取词</option>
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

  <!-- 最近调用 -->
  <section class="panel" id="panel-recent" hidden>
    <div class="card">
      <h2>最近查词的情况 <span id="recentCount" style="font-size:12px;color:#9a9a9a;font-weight:400"></span></h2>
      <div class="source-help">
        <b>颜色怎么看：</b><br/>
        <span class="tag own">自带音频</span> 词库里已存好的离线音频，直接播放（先用 open-learner-dict，没有再用 word-atlas）；<br/>
        <span class="tag youdao">有道合成</span> 前两种都没有时，这次临时找有道念的，之后会存下来；<br/>
        <span class="tag none">暂无音频</span> 没找到读音；<span class="tag err">请求失败</span> 这次查询没成功。<br/>
        <span style="font-size:11px;opacity:.75">离线音频来源：open-learner-dict v1.1.0（CC BY-SA 4.0）、word-atlas。</span>
      </div>
      <div class="stats" id="recentStats"></div>
      <div class="filters">
        <button class="fchip on" data-f="all" onclick="setFilter('all')">全部</button>
        <button class="fchip" data-f="own" onclick="setFilter('own')">自带音频</button>
        <button class="fchip" data-f="youdao" onclick="setFilter('youdao')">有道合成</button>
        <button class="fchip" data-f="other" onclick="setFilter('other')">无声 / 失败</button>
        <button class="detail-btn" style="margin-left:auto" onclick="loadRecent()">↻ 刷新</button>
      </div>
      <div id="recentList">加载中…</div>
    </div>
  </section>
</div>
<script>
var recentItems=[], recentFilter='all', recentTimer=null;
function switchTab(name){
  document.querySelectorAll('.tab').forEach(function(b){b.classList.toggle('active',b.dataset.tab===name)});
  document.getElementById('panel-intro').hidden=(name!=='intro');
  document.getElementById('panel-api').hidden=(name!=='api');
  document.getElementById('panel-recent').hidden=(name!=='recent');
  if(name==='recent'){
    loadRecent();
    if(!recentTimer)recentTimer=setInterval(function(){if(!document.getElementById('panel-recent').hidden)loadRecent()},3000);
  }else if(recentTimer){clearInterval(recentTimer);recentTimer=null}
}
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]})}
function sourceTag(s){
  if(s==='own')return '<span class="tag own">自带音频</span>';
  if(s==='youdao')return '<span class="tag youdao">有道合成</span>';
  if(s==='error'||s==='err')return '<span class="tag err">请求失败</span>';
  return '<span class="tag none">暂无音频</span>';
}
function setFilter(f){
  recentFilter=f;
  document.querySelectorAll('.fchip').forEach(function(b){b.classList.toggle('on',b.dataset.f===f)});
  renderRecent();
}
async function loadRecent(){
  try{
    var d=await (await fetch('/api/recent')).json();
    recentItems=d.items||[];
    renderRecent();
  }catch(e){document.getElementById('recentList').innerHTML='<div class="err">记录加载失败</div>'}
}
function renderRecent(){
  var items=recentItems;
  var own=items.filter(function(x){return x.source==='own'}).length;
  var yd=items.filter(function(x){return x.source==='youdao'}).length;
  var bad=items.filter(function(x){return x.source==='error'||x.status>=400}).length;
  var none=items.length-own-yd-bad;
  document.getElementById('recentCount').textContent='（最近 '+items.length+' / 100 条）';
  document.getElementById('recentStats').innerHTML=
    '<div class="stat"><b>'+items.length+'</b><span>总查询</span></div>'+
    '<div class="stat"><b style="color:#3d8b12">'+own+'</b><span>自带音频</span></div>'+
    '<div class="stat"><b style="color:#b36b00">'+yd+'</b><span>有道合成</span></div>'+
    '<div class="stat"><b style="color:#d64545">'+(bad+none)+'</b><span>无声 / 失败</span></div>';
  var shown=items.filter(function(x){
    if(recentFilter==='all')return true;
    if(recentFilter==='other')return x.source==='none'||x.source==='error'||x.status>=400;
    return x.source===recentFilter;
  });
  var box=document.getElementById('recentList');
  if(!shown.length){box.innerHTML='<div class="hint" style="text-align:center;padding:20px 0">暂时没有这类记录，去「功能介绍」里查个词试试</div>';return;}
  box.innerHTML=shown.map(function(x,i){
    var r=x.response||{};
    var h='<div class="call"><div class="call-top">'+
      '<span class="call-time">'+esc(x.time)+'</span>'+
      '<span class="call-word">'+esc(x.word)+'</span>'+
      '<span class="call-tr">'+esc(r.translation||'—')+'</span>'+
      sourceTag(x.source)+'</div>'+
      '<div class="call-sub">';
    if(r.phonetic)h+='<span class="ph">'+esc(r.phonetic)+'</span>';
    h+='<span>'+(r.cached?'已存好的音频':'这次新取的音频')+'</span>';
    if(r.audio_url)h+='<button class="play" data-u="'+esc(r.audio_url)+'" onclick="play(this.dataset.u)">▶ 听一下</button>';
    h+='<span>'+(x.status===200?'成功':'失败 '+x.status)+' · '+x.ms+' 毫秒</span>';
    h+='<button class="detail-btn" style="margin-left:auto" onclick="toggleDetail(this)">看请求和返回</button></div>';
    h+='<div class="call-detail" hidden><div><b>请求：</b>GET '+esc(x.request)+'</div>'+
       '<div><b>返回状态：</b>'+x.status+(x.error?' · '+esc(x.error):'')+'</div>'+
       '<pre>'+esc(JSON.stringify(r,null,2))+'</pre></div></div>';
    return h;
  }).join('');
}
function toggleDetail(btn){var d=btn.closest('.call').querySelector('.call-detail');d.hidden=!d.hidden;btn.textContent=d.hidden?'看请求和返回':'收起'}

var API_MAP={
  '/api/pronounce':{param:'word',ph:'如 hello'},
  '/api/examples/index':{param:null},
  '/api/examples/stats':{param:null},
  '/api/examples':{param:'cefr',ph:'如 B1,B2（也可改用 band=四级）'},
  '/api/examples/{pk}':{param:'pk',ph:'如 wa:ex2:library'},
  '/api/words':{param:'q',ph:'如 wat'},
  '/api/dicts':{param:null},
  '/api/dicts/{name}/entries':{param:'name',ph:'如 小学 / KET / 四级'},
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
  var sel=document.getElementById('apiSel').value;
  var opt=API_MAP[sel];
  var url=sel;
  var raw=document.getElementById('apiParam').value.trim();
  if(sel.indexOf('{name}')>=0)url=sel.replace('{name}',encodeURIComponent(raw));
  else if(opt.param)url=sel+'?'+opt.param+'='+encodeURIComponent(raw);
  var out=document.getElementById('apiOut');out.textContent='请求中…';
  try{
    var r=await fetch(url),t=await r.text(),pretty=t;
    try{pretty=JSON.stringify(JSON.parse(t),null,2)}catch(e){}
    out.textContent='HTTP '+r.status+'\\n'+pretty;
  }catch(e){out.textContent='网络错误'}
}

function groupOf(n){
  if(/^(小学|初中|高中|中考|高考|新概念英语)$/.test(n))return '中小学 / 课程';
  if(/KET|PET|FCE|PETS|托业/.test(n))return '剑桥与等级考试';
  if(/四级|六级|大学英语|专四|专八|AB级/.test(n))return '大学英语';
  if(/考研|研究生|考博|MBA|同等学力|专升本|成人本科|职称/.test(n))return '升学与职称';
  if(/雅思|托福|GRE|GMAT|SAT/.test(n))return '出国考试';
  return '专项与进阶';
}
async function loadDicts(){
  var box=document.getElementById('dictGroups');
  try{
    var d=await (await fetch('/api/dicts')).json();
    document.getElementById('dictCount').textContent='（'+d.dicts.length+' 套 · '+d.vocab_size.toLocaleString()+' 词）';
    var groups={};
    d.dicts.forEach(function(n){var g=groupOf(n);(groups[g]=groups[g]||[]).push(n)});
    var order=['中小学 / 课程','剑桥与等级考试','大学英语','升学与职称','出国考试','专项与进阶'];
    var keys=order.filter(function(k){return groups[k]}).concat(Object.keys(groups).filter(function(k){return order.indexOf(k)<0}));
    box.innerHTML=keys.map(function(g){
      return '<div class="g-title">'+g+' · '+groups[g].length+' 套</div><div class="chips">'+
        groups[g].map(function(n){return '<span class="chip">'+n+'</span>'}).join('')+'</div>';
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
    var html='';
    if(d.image_url){html+='<div style="text-align:center;margin-bottom:8px"><img src="'+d.image_url+'" style="width:110px;height:110px;object-fit:cover;border-radius:14px"/></div>';}
    html+='<div class="word">'+d.word;
    if(d.uk_audio_url){html+=' <button class="play" data-u="'+d.uk_audio_url+'" onclick="play(this.dataset.u)" title="英音">UK</button>';}
    if(d.us_audio_url){html+=' <button class="play" data-u="'+d.us_audio_url+'" onclick="play(this.dataset.u)" title="美音">US</button>';}
    html+='</div>';
    if(d.uk_phonetic||d.us_phonetic){html+='<div class="ph">英 '+(d.uk_phonetic||'—')+' · 美 '+(d.us_phonetic||'—')+'</div>';}
    if(d.translation){html+='<div class="tr">'+d.translation+'</div>';}
    else{html+='<div class="tr" style="color:#aaa">（词库暂无中文释义）</div>';}
    if(d.en_definition){html+='<div class="tr" style="font-size:13px;color:#5a6b7c;margin-top:6px">'+d.en_definition+'</div>';}
    if(d.example_audio_url||d.example2_audio_url||d.example_en||d.example2_en){html+='<div style="text-align:center;margin-top:8px">'+
      (d.example_audio_url?'<button class="play" data-u="'+d.example_audio_url+'" onclick="play(this.dataset.u)" title="例句朗读">例句 1</button> ':'')+
      (d.example2_audio_url?'<button class="play" data-u="'+d.example2_audio_url+'" onclick="play(this.dataset.u)" title="第二例句朗读">例句 2</button>':'')+'</div>';}
    if(d.example_en||d.example2_en){html+='<div style="margin-top:8px;font-size:13px;color:#3b4a58;line-height:1.6">'+
      (d.example_en?'<div>1. '+d.example_en+(d.example_zh?'<br><span style="color:#889">'+d.example_zh+'</span>':'')+'</div>':'')+
      (d.example2_en?'<div>2. '+d.example2_en+(d.example2_zh?'<br><span style="color:#889">'+d.example2_zh+'</span>':'')+'</div>':'')+'</div>';}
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
