"""批量预拉取发音音频（断点续传：已缓存的词自动跳过）。

用法：
  # 预拉取全部 bundled 词库（默认，英音）
  python -m pronounce_svc.seed --source dicts
  # 仅预拉取 xgn_study 课程词库
  python -m pronounce_svc.seed --source xgn
  # 从某个 Qwerty Learner 词库 JSON 拉取
  python -m pronounce_svc.seed --source qwerty --qwerty cet4.json
  # 指定若干词
  python -m pronounce_svc.seed --source list --words hello,water,apple --accent us
"""
import argparse
import json
import os
import time

from .core import cached_audio_count, get_pronunciation
from .vocab import DICTS_DIR, TRANSLATIONS

XGN_COURSES = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "..", "xgn_study", "backand", "app", "seed_data", "courses.json"
)


def words_from_list(words):
    return [w.strip().lower() for w in (words or "").split(",") if w.strip()]


def words_from_translations():
    return list(TRANSLATIONS.keys())


def words_from_xgn(path):
    books = json.load(open(path, encoding="utf-8"))
    out = []
    for b in books:
        for u in b.get("units", []):
            for l in u.get("lessons", []):
                for v in (l.get("vocab") or []):
                    w = (v.get("en") or "").strip().lower()
                    if w:
                        out.append(w)
    return out


def words_from_qwerty(path):
    data = json.load(open(path, encoding="utf-8"))
    out = []
    if isinstance(data, list):
        for it in data:
            if isinstance(it, dict):
                w = (it.get("en") or it.get("name") or "").strip().lower()
                if w:
                    out.append(w)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", choices=["dicts", "xgn", "qwerty", "list"],
                    default="dicts")
    ap.add_argument("--xgn", default=XGN_COURSES)
    ap.add_argument("--qwerty")
    ap.add_argument("--words")
    ap.add_argument("--accent", default="uk")
    ap.add_argument("--delay", type=float, default=0.4)
    args = ap.parse_args()

    if args.source == "dicts":
        words = words_from_translations()
    elif args.source == "xgn":
        words = words_from_xgn(args.xgn)
    elif args.source == "qwerty":
        words = words_from_qwerty(args.qwerty)
    else:
        words = words_from_list(args.words)

    seen, uniq = set(), []
    for w in words:
        if w not in seen:
            seen.add(w)
            uniq.append(w)
    words = uniq

    print(f"待处理 {len(words)} 词，已缓存音频 {cached_audio_count()}")
    ok = skip = no_audio = 0
    for i, w in enumerate(words, 1):
        r = get_pronunciation(w, prefer=args.accent, force=False)
        if r and r.get("audio_url"):
            ok += 1
        elif r and r.get("cached"):
            skip += 1
        else:
            no_audio += 1
        if i % 50 == 0 or i == len(words):
            print(f"[{i}/{len(words)}] 拉取={ok} 已存在={skip} 无音频={no_audio}  last={w}")
        if args.delay:
            time.sleep(args.delay)
    print(f"完成: 新增音频={ok} 已存在={skip} 无音频={no_audio}")


if __name__ == "__main__":
    main()
