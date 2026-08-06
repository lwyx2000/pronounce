"""词库加载（共用模块核心数据层）。

自动扫描本包的 ``dicts/`` 目录，加载所有 Qwerty Learner 风格词典 JSON：
    [{"name": "cancel", "trans": ["取消"], "ukphone": "'kænsl", "usphone": "..."}]
以及自定义 ``{word: "中文"}`` 词库（如 xgn_study.json）。

合并为两份全局表：
  - TRANSLATIONS: {lower_word: "中文释义"}   供 /api/pronounce 返回释义
  - PHONETICS:    {lower_word: {"uk":..,"us":..}}  本地音标，离线可用

加载顺序：先加载通用词库，最后加载 ``xgn_study.json``（课程专属，覆盖同词释义）。
其他项目 ``pip install -e .`` 后即可 ``from pronounce_svc.vocab import translate``。
"""
import json
import os
from typing import Dict, List, Optional

PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))
DICTS_DIR = os.path.join(PACKAGE_DIR, "dicts")

# 优先级最后加载（覆盖同词释义）的词库文件名
_PRIORITY_LAST = ("xgn_study.json",)


def _norm_trans(v) -> str:
    if isinstance(v, list):
        return " / ".join(str(x).strip() for x in v if str(x).strip())
    return str(v or "").strip()


def _word_of(it: dict) -> str:
    return (it.get("name") or it.get("word") or it.get("en")
            or it.get("term") or "").strip().lower()


def _trans_of(it: dict) -> str:
    t = (it.get("trans") or it.get("translation") or it.get("zh")
         or it.get("mean"))
    return _norm_trans(t)


def _phones_of(it: dict):
    uk = (it.get("ukphone") or "").strip()
    us = (it.get("usphone") or "").strip()
    return uk, us


def _load_file(path: str, translations: Dict[str, str],
               phonetics: Dict[str, dict], override: bool = False) -> None:
    try:
        raw = json.load(open(path, encoding="utf-8"))
    except Exception as e:  # noqa
        print(f"[warn] dict load failed {os.path.basename(path)}: {e}")
        return
    if isinstance(raw, list):
        for it in raw:
            if isinstance(it, str):  # 允许纯字符串词表
                w = it.strip().lower()
                if w and (override or w not in translations):
                    translations[w] = translations.get(w, "")
                continue
            if not isinstance(it, dict):
                continue
            w = _word_of(it)
            if not w:
                continue
            tr = _trans_of(it)
            if tr and (override or w not in translations):
                translations[w] = tr
            uk, us = _phones_of(it)
            if (uk or us) and (override or w not in phonetics):
                phonetics[w] = {"uk": uk, "us": us}
    elif isinstance(raw, dict):
        for k, v in raw.items():
            w = str(k).strip().lower()
            if not w:
                continue
            tr = _norm_trans(v)
            if tr and (override or w not in translations):
                translations[w] = tr


def _build():
    translations: Dict[str, str] = {}
    phonetics: Dict[str, dict] = {}
    if not os.path.isdir(DICTS_DIR):
        return translations, phonetics
    files = sorted(f for f in os.listdir(DICTS_DIR) if f.endswith(".json"))
    normal = [f for f in files if f not in _PRIORITY_LAST]
    last = [f for f in files if f in _PRIORITY_LAST]
    for f in normal:
        _load_file(os.path.join(DICTS_DIR, f), translations, phonetics,
                   override=False)
    for f in last:
        _load_file(os.path.join(DICTS_DIR, f), translations, phonetics,
                   override=True)
    return translations, phonetics


TRANSLATIONS, PHONETICS = _build()


def available_dicts() -> List[str]:
    if not os.path.isdir(DICTS_DIR):
        return []
    return sorted(f for f in os.listdir(DICTS_DIR) if f.endswith(".json"))


def translate(word: str) -> Optional[str]:
    return TRANSLATIONS.get((word or "").strip().lower())


def phonetic_of(word: str, accent: str = "uk") -> Optional[str]:
    p = PHONETICS.get((word or "").strip().lower())
    if not p:
        return None
    if accent == "us":
        return p.get("us") or p.get("uk") or None
    return p.get("uk") or p.get("us") or None


def size() -> int:
    return len(TRANSLATIONS)
