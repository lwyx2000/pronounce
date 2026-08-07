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
import re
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


# ---------------------------------------------------------------------------
# 键归一化：把源词库里的「别名/变体/畸形键」拆成规范单词，
# 使翻译查得到、批量预取能取到单条发音（dictionaryapi.dev 对整串别名取不到音频）。
# ---------------------------------------------------------------------------
# 已知畸形键（解析瑕疵）：旧键 -> (新键, 新释义 or None 保留原释义)
_KEY_FIXES: Dict[str, tuple] = {
    '"false"': ("false", None),
    "regardlessof": ("regardless of", None),
    "vperiodically": ("periodically", "adv. 周期性地；偶尔；定期地（regularly）"),
}

_SPLIT_RE = re.compile(r"[/\\,]")
_PAREN_RE = re.compile(r"^([^(]+)\(([^)]+)\)$")


def _normalize_keys(translations: Dict[str, str]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for k, v in translations.items():
        # 1) 已知畸形键
        if k in _KEY_FIXES:
            nk, nv = _KEY_FIXES[k]
            out[nk] = nv if nv is not None else v
            continue
        # 2) 括号变体 word(spelling) -> word, spelling
        if "(" in k and ")" in k:
            m = _PAREN_RE.match(k)
            if m:
                a = m.group(1).strip().lower()
                b = m.group(2).strip().lower()
                if a:
                    out[a] = v
                if b:
                    # 括号内可能仍是别名/逗号串（如 be (am, is, are)），继续拆分
                    if _SPLIT_RE.search(b):
                        for part in _SPLIT_RE.split(b):
                            p = part.strip().lower()
                            if p:
                                out.setdefault(p, v)
                    else:
                        out.setdefault(b, v)
                continue
        # 3) 斜杠/反斜杠别名 a/b/c -> a, b, c
        if _SPLIT_RE.search(k):
            for part in _SPLIT_RE.split(k):
                p = part.strip().lower()
                if p:
                    out.setdefault(p, v)
            continue
        out[k] = v
    # 末遍：确保畸形键修正的释义覆盖（避免被后加载的同词释义冲掉）
    for _old, (_nk, _nv) in _KEY_FIXES.items():
        if _nv is not None:
            out[_nk] = _nv
    return out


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
    return _normalize_keys(translations), phonetics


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
