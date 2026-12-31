"""发音核心逻辑（共用模块）。

底层数据：MySQL pronounce_svc 库（word/phrase/audio/image/dict/dict_entry）+ Redis 启动加载；
媒体文件全部在容器外宿主目录，bind mount 到 /data/media，数据库只存相对路径。

- 音标：优先 word 表的 uk_phonetic / us_phonetic，缺失时回退内置词库 PHONETICS。
- 音频按口音三级优先（由 word 表 uk_audio_id / us_audio_id 外键体现，导入见
        scripts/import_openlearner_audio.py）：
        1. open-learner-dict v1.1.0 离线双音（source='openlearner'，openlearner/audio/{uk,us}/）
        2. word-atlas 开源音频（wordatlas/audio/{uk,us}/，无法区分口音时两外键指向同一条记录）
        3. 有道 TTS（type=2 英音 / type=1 美音），请求即落盘并登记发音表，下次补到自有音频时
           只需替换 word 表外键，无需改代码。
- 释义：word 表 meaning（启动加载 Redis），兼容回退内置 vocab.TRANSLATIONS。

对外主入口：``get_pronunciation(word, prefer, force)``。
"""
import os
import re
import time
import requests
from urllib.parse import quote

from . import lexicon as lx
from .vocab import PHONETICS, TRANSLATIONS

DATA_DIR = os.environ.get("DATA_DIR", "/data")
MEDIA_DIR = os.environ.get("MEDIA_DIR", "/data/media")
AUDIO_DIR = os.path.join(MEDIA_DIR, "audio")  # 兼容旧导出名
YOUDAO_DIR = os.path.join(MEDIA_DIR, "audio", "youdao")
LEGACY_DIR = os.path.join(MEDIA_DIR, "audio", "legacy")
API_BASE = "https://api.dictionaryapi.dev/api/v2/entries/en"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}
SKIP_NATIVE_AUDIO = os.environ.get("SKIP_NATIVE_AUDIO") == "1"

os.makedirs(YOUDAO_DIR, exist_ok=True)


# ---------------- 工具 ----------------
def safe_name(word):
    return re.sub(r"[^a-z0-9]", "_", word.lower())


def _wrap_phonetic(v: str):
    v = (v or "").strip()
    if not v:
        return None
    if not v.startswith("/"):
        v = "/" + v
    if not v.endswith("/"):
        v = v + "/"
    return v


def _bundled_phonetic(word, prefer):
    p = PHONETICS.get(word.lower())
    if not p:
        return None
    v = p.get("us") if prefer == "us" else (p.get("uk") or p.get("us"))
    return _wrap_phonetic(v)


def _accent_rank(audio_url, prefer):
    low = (audio_url or "").lower()
    if "-uk" in low:
        base = 0
    elif "-us" in low:
        base = 1
    elif "-au" in low:
        base = 2
    else:
        base = 3
    if prefer == "us" and base == 0:
        base = 6
    if prefer == "uk" and base in (1, 2):
        base = 6
    return base


# ---------------- 有道 TTS（请求即落盘） ----------------
def _youdao_audio(word, prefer):
    """有道词典发音（keyless，国内可达，稳定）：type=1 美音 / type=2 英音。"""
    t = 1 if prefer == "us" else 2
    url = f"https://dict.youdao.com/dictvoice?audio={quote(word)}&type={t}"
    for _ in range(2):
        try:
            r = requests.get(url, headers=HEADERS, timeout=15)
            if r.status_code == 200 and len(r.content) > 500:
                return r.content
        except Exception as e:  # noqa
            print("[warn] youdao audio failed:", word, e, flush=True)
    return None


def _save_youdao(word, accent, force=False):
    """请求有道 TTS 并落盘到宿主目录，登记发音表 + 回填 word 外键。

    force=True 时用带毫秒时间戳的新文件名，绝不覆盖已有音频，保留回滚能力。
    """
    content = _youdao_audio(word, accent)
    if content is None:
        return None
    if force:
        rel = f"audio/youdao/{safe_name(word)}_{accent}_{int(time.time() * 1000)}.mp3"
    else:
        rel = f"audio/youdao/{safe_name(word)}_{accent}.mp3"
    path = os.path.join(MEDIA_DIR, rel)
    with open(path, "wb") as f:
        f.write(content)
    aid = lx.register_audio(rel, "youdao", accent, "word")
    if aid:
        lx.ensure_word(word, "runtime")
        lx.link_word_audio_by_word(word, accent, aid)
    return rel


# ---------------- 兼容旧接口（库调用） ----------------
def fetch_from_api(word, prefer="auto", timeout=20):
    """兼容旧调用：直接拉 dictionaryapi.dev + 有道兜底，返回 (phonetic, filename, accent)。"""
    w = (word or "").strip().lower()
    phonetic, native_audio = None, None
    if not SKIP_NATIVE_AUDIO:
        try:
            r = requests.get(f"{API_BASE}/{quote(w)}", headers=HEADERS, timeout=timeout)
            if r.status_code == 200:
                entries = r.json() if isinstance(r.json(), list) else []
                for entry in entries:
                    if entry.get("phonetic"):
                        phonetic = entry.get("phonetic")
                        break
                cands = []
                for entry in entries:
                    for p in entry.get("phonetics", []) or []:
                        if p.get("audio"):
                            cands.append((_accent_rank(p["audio"], prefer), p["audio"]))
                cands.sort(key=lambda x: x[0])
                for _, a in cands[:3]:
                    au = a if not a.startswith("//") else "https:" + a
                    try:
                        ar = requests.get(au, headers=HEADERS, timeout=8)
                        if ar.status_code == 200 and len(ar.content) > 200:
                            native_audio = ar.content
                            break
                    except Exception:
                        pass
        except Exception as e:  # noqa
            print("[warn] dict meta failed:", w, e, flush=True)
    if phonetic is None:
        phonetic = _bundled_phonetic(w, prefer)
    audio_bytes = native_audio if native_audio is not None else _youdao_audio(w, prefer)
    accent = "us" if prefer == "us" else "uk"
    if audio_bytes is None:
        return (phonetic, None, accent)
    fn = safe_name(w) + ".mp3"
    with open(os.path.join(YOUDAO_DIR, fn), "wb") as f:
        f.write(audio_bytes)
    return (phonetic, fn, accent)


def lookup_cache(word):
    rec = lx.get_word(word)
    if not rec:
        return None
    rel = lx.get_audio_rel(rec["uk_audio_id"] or rec["us_audio_id"])
    return (rec["uk_phonetic"] or rec["us_phonetic"] or None,
            os.path.basename(rel) if rel else None,
            "us" if rec["us_audio_id"] and not rec["uk_audio_id"] else "uk")


def save_cache(word, phonetic, audio_file, accent):
    rel = lx.find_audio_by_filename(audio_file)
    if not rel:
        rel = f"audio/youdao/{audio_file}"
    aid = lx.register_audio(rel, "youdao", accent, "word")
    if aid:
        lx.ensure_word(word, "runtime")
        lx.link_word_audio_by_word(word.lower(), accent, aid)


def cached_audio_count():
    return lx.cached_audio_count()


# ---------------- 主入口 ----------------
def _url_of(audio_id):
    rel = lx.get_audio_rel(audio_id) if audio_id else None
    return f"/media/{rel}" if rel else None


def get_pronunciation(word, prefer="auto", force=False, session=None):
    """对外主入口。session 为可选 set，记录本次新抓取到的词（供 seed 统计）。

    force=True 时强制重新请求对应口音的有道 TTS 并生成新文件（不覆盖旧文件）。
    返回值保留原有 6 个字段以兼容调用方，同时新增双音/插画/例句朗读 URL。
    """
    w = (word or "").strip().lower()
    # 只接受英文单词/短语，避免中文、超长串、纯符号触发无意义的有道请求与脏词入库
    if not w or len(w) > 60 or not re.fullmatch(r"[a-z][a-z'\- ]*", w):
        return None
    rec = lx.get_word(w)
    accent = "us" if prefer == "us" else "uk"
    phonetic = None
    if rec:
        phonetic = _wrap_phonetic(rec["us_phonetic"] if accent == "us"
                                  else (rec["uk_phonetic"] or rec["us_phonetic"]))
    if not phonetic:
        phonetic = _bundled_phonetic(w, prefer)

    aid, cached = None, False
    if rec and not force:
        if prefer == "auto":
            aid = rec["uk_audio_id"] or rec["us_audio_id"]
        else:
            aid = rec["us_audio_id"] if accent == "us" else rec["uk_audio_id"]
        cached = bool(aid)

    if not aid or force:
        rel_new = _save_youdao(w, accent, force=force)
        if rel_new:
            aid = lx.audio_id_by_rel(rel_new)
            cached = False
            if session is not None:
                session.add(w)
        elif rec:
            aid = rec["us_audio_id"] if accent == "us" else rec["uk_audio_id"]
            cached = bool(aid)
        rec = lx.get_word(w) or rec

    rel = lx.get_audio_rel(aid) if aid else None
    if rel and rec and rel == lx.get_audio_rel(rec["uk_audio_id"]) and rel != lx.get_audio_rel(rec["us_audio_id"]):
        actual_accent = "uk"
    elif rel and rec and rel == lx.get_audio_rel(rec["us_audio_id"]) and rel != lx.get_audio_rel(rec["uk_audio_id"]):
        actual_accent = "us"
    else:
        actual_accent = accent

    rec = rec or {}
    translation = rec.get("meaning") or TRANSLATIONS.get(w) or None
    en_definition = rec.get("en_definition") or None
    img = lx.get_image_rel(rec.get("image_id"))
    ex1 = lx.get_example_by_audio(rec.get("ex_audio_id")) or {}
    ex2 = lx.get_example_by_audio(rec.get("ex2_audio_id")) or {}
    return {
        "word": w,
        "phonetic": phonetic,
        "audio_url": f"/media/{rel}" if rel else None,
        "translation": translation,
        "en_definition": en_definition,
        "cached": cached,
        "accent": actual_accent,
        "uk_phonetic": _wrap_phonetic(rec.get("uk_phonetic")),
        "us_phonetic": _wrap_phonetic(rec.get("us_phonetic")),
        "uk_audio_url": _url_of(rec.get("uk_audio_id")),
        "us_audio_url": _url_of(rec.get("us_audio_id")),
        "image_url": f"/media/{img}" if img else None,
        "example_audio_url": _url_of(rec.get("ex_audio_id")),
        "example2_audio_url": _url_of(rec.get("ex2_audio_id")),
        "example_en": ex1.get("text_en") or ex1.get("example_en") or None,
        "example_zh": ex1.get("text_zh") or ex1.get("example_zh") or None,
        "example2_en": ex2.get("text_en") or ex2.get("example_en") or None,
        "example2_zh": ex2.get("text_zh") or ex2.get("example_zh") or None,
    }
