"""发音核心逻辑（共用模块）。

- 音标：优先 dictionaryapi.dev 的 IPA；失败则用 bundled PHONETICS（Qwerty 词库自带音标，离线可用）。
- 音频：优先 dictionaryapi.dev 原生录音；失败回退有道 TTS（keyless，国内稳定可达）。
- 中文释义：来自 vocab.TRANSLATIONS（Qwerty 词库 + xgn_study 课程词库）。
- 本地缓存：SQLite（word -> phonetic/audio_file/accent），已缓存直接返回，避免重复拉取。

对外主入口：``get_pronunciation(word, prefer, force)``。
"""
import os
import re
import sqlite3
import requests
from datetime import datetime, timezone
from urllib.parse import quote

from .vocab import PHONETICS, TRANSLATIONS

DATA_DIR = os.environ.get("DATA_DIR", "/data")
AUDIO_DIR = os.path.join(DATA_DIR, "audio")
DB_PATH = os.path.join(DATA_DIR, "cache.db")

API_BASE = "https://api.dictionaryapi.dev/api/v2/entries/en"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}

os.makedirs(AUDIO_DIR, exist_ok=True)

# 批量预取时若 dictionaryapi.dev 音频 CDN 长期不可用，可设 SKIP_NATIVE_AUDIO=1
# 直接走有道 TTS 兜底，把预取速度从 ~5s/词 提升到 ~1.5s/词。
# 在线按需接口（server）默认不加此变量，仍优先原生发音。
SKIP_NATIVE_AUDIO = os.environ.get("SKIP_NATIVE_AUDIO") == "1"


# ---------------- 缓存（SQLite） ----------------
def _conn():
    c = sqlite3.connect(DB_PATH)
    c.execute("PRAGMA busy_timeout=5000")  # 并发写入（prefetch 与在线服务）等待而非报错
    c.execute(
        "CREATE TABLE IF NOT EXISTS words("
        "word TEXT PRIMARY KEY, phonetic TEXT, audio_file TEXT, "
        "accent TEXT, fetched_at TEXT)"
    )
    return c


def lookup_cache(word):
    c = _conn()
    row = c.execute(
        "SELECT phonetic, audio_file, accent FROM words WHERE word=?", (word,)
    ).fetchone()
    c.close()
    return row  # (phonetic, audio_file, accent) or None


def save_cache(word, phonetic, audio_file, accent):
    try:
        c = _conn()
        c.execute(
            "INSERT OR REPLACE INTO words VALUES(?,?,?,?,?)",
            (word, phonetic, audio_file, accent,
             datetime.now(timezone.utc).isoformat()),
        )
        c.commit()
        c.close()
    except Exception as e:  # noqa
        print("[warn] save_cache failed:", word, e)


def cached_audio_count():
    c = _conn()
    n = c.execute(
        "SELECT COUNT(*) FROM words WHERE audio_file IS NOT NULL"
    ).fetchone()[0]
    c.close()
    return n


# ---------------- 工具 ----------------
def safe_name(word):
    return re.sub(r"[^a-z0-9]", "_", word.lower())


def _accent_rank(audio_url, prefer):
    """给候选音频按偏好打分，越小越优先。prefer: uk / us / auto"""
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


def _wrap_phonetic(v: str) -> str:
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


# ---------------- 拉取 + 缓存 ----------------
def _youdao_audio(word, prefer):
    """有道词典发音（keyless，国内可达，稳定）：type=2 英音 / type=1 美音。"""
    t = 1 if prefer == "us" else 2
    url = f"https://dict.youdao.com/dictvoice?audio={quote(word)}&type={t}"
    for _ in range(2):
        try:
            r = requests.get(url, headers=HEADERS, timeout=15)
            if r.status_code == 200 and len(r.content) > 500:
                return r.content
        except Exception as e:  # noqa
            print("[warn] youdao audio failed:", word, e)
    return None


def fetch_from_api(word, prefer="auto", timeout=20):
    """拉取音标 + 音频并落盘。
    音标优先 dictionaryapi.dev（IPA），失败用 bundled PHONETICS；
    音频优先原生录音，失败回退有道 TTS。
    返回 (phonetic, audio_file_or_None, accent)。"""
    phonetic = None
    native_audio = None

    if not SKIP_NATIVE_AUDIO:
        try:
            r = requests.get(
                f"{API_BASE}/{quote(word)}", headers=HEADERS, timeout=timeout
            )
            if r.status_code == 200:
                entries = r.json() if isinstance(r.json(), list) else []
                for entry in entries:
                    if entry.get("phonetic"):
                        phonetic = entry.get("phonetic")
                        break
                candidates = []
                for entry in entries:
                    for p in entry.get("phonetics", []) or []:
                        a = p.get("audio")
                        if a:
                            candidates.append((_accent_rank(a, prefer), a))
                candidates.sort(key=lambda x: x[0])
                for _, a in candidates[:3]:
                    au = a if not a.startswith("//") else "https:" + a
                    try:
                        ar = requests.get(au, headers=HEADERS, timeout=8)
                        if ar.status_code == 200 and len(ar.content) > 200:
                            native_audio = ar.content
                            break
                    except Exception:
                        pass
        except Exception as e:  # noqa
            print("[warn] dict meta failed:", word, e)

    # 音标兜底：bundled 词库自带音标（无需联网）
    if phonetic is None:
        phonetic = _bundled_phonetic(word, prefer)

    audio_bytes = native_audio
    if audio_bytes is None:
        audio_bytes = _youdao_audio(word, prefer)

    accent = "uk" if prefer in ("auto", "uk") else "us"
    if audio_bytes is None:
        return (phonetic, None, accent)
    fn = safe_name(word) + ".mp3"
    with open(os.path.join(AUDIO_DIR, fn), "wb") as f:
        f.write(audio_bytes)
    return (phonetic, fn, accent)


def get_pronunciation(word, prefer="auto", force=False, session=None):
    """对外主入口。session 为可选 set，记录本次新抓取到的词（供 seed 统计）。"""
    w = (word or "").strip().lower()
    if not w:
        return None
    row = None if force else lookup_cache(w)
    if row:
        phonetic, audio_file, accent = row
        return {
            "word": w,
            "phonetic": phonetic,
            "audio_url": f"/audio/{audio_file}" if audio_file else None,
            "translation": TRANSLATIONS.get(w) or None,
            "cached": True,
            "accent": accent,
        }
    phonetic, audio_file, accent = fetch_from_api(w, prefer)
    if audio_file:
        save_cache(w, phonetic, audio_file, accent)
        if session is not None:
            session.add(w)
    return {
        "word": w,
        "phonetic": phonetic,
        "audio_url": f"/audio/{audio_file}" if audio_file else None,
        "translation": TRANSLATIONS.get(w) or None,
        "cached": False,
        "accent": accent,
    }
