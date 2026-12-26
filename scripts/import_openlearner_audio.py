#!/usr/bin/env python3
"""把 open-learner-dict v1.1.0 的离线英/美双音导入发音服务。

音源优先级（按口音逐个词判定）：
  1. open-learner-dict（本脚本导入，source='openlearner'，新目录 openlearner/audio/{uk,us}/）
  2. word-atlas（原有自带音频）
  3. 有道 TTS（运行时兜底，保持原有逻辑）

只改 word 表的 uk_audio_id / us_audio_id 外键和 audio 表登记，不删任何旧音频，可回滚。
导入后需重启 pronounce-svc，让 lexicon.init() 把新的外键重载进 Redis。

用法（在 53 宿主执行）：
  python3 import_openlearner_audio.py --mdd /home/sos/openlearner_work/open-learner-dict.mdd
  python3 import_openlearner_audio.py --dry-run
"""
import argparse
import os
import re
import sys

import pymysql

# MDD 资源：\uk\for.mp3、\us\math.mp3；短语是 ph_xxx.mp3，不属于 word 表，跳过
RESOURCE = re.compile(r"\\(uk|us)\\([a-z0-9._-]+)\.mp3\Z")


def connect():
    return pymysql.connect(
        host=os.environ.get("MYSQL_HOST", "172.17.0.1"),
        port=int(os.environ.get("MYSQL_PORT", "3306")),
        user=os.environ.get("MYSQL_USER", "root"),
        password=os.environ.get("MYSQL_PASSWORD", "qwe123"),
        database=os.environ.get("MYSQL_DB", "pronounce_svc"),
        charset="utf8mb4",
    )


def extract(mdd_path, media_root, dry_run):
    from mdict_utils.base.readmdict import MDD

    mdd = MDD(mdd_path)
    target_root = os.path.join(media_root, "openlearner", "audio")
    found = {}
    written = 0
    skipped_phrase = 0
    for key, content in mdd.items():
        try:
            k = key.decode("utf-8") if isinstance(key, bytes) else str(key)
        except UnicodeDecodeError:
            continue
        m = RESOURCE.match(k)
        if not m:
            continue
        accent, stem = m.group(1), m.group(2)
        if stem.startswith("ph_"):
            skipped_phrase += 1
            continue
        if not content or not content.startswith(b"ID3") and len(content) < 500:
            continue
        rel = f"openlearner/audio/{accent}/{stem}.mp3"
        found[(stem.lower(), accent)] = rel
        if dry_run:
            continue
        path = os.path.join(target_root, accent, stem + ".mp3")
        if os.path.exists(path) and os.path.getsize(path) == len(content):
            continue
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(content)
        written += 1
    return found, written, skipped_phrase


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mdd", default="/home/sos/openlearner_work/open-learner-dict.mdd")
    ap.add_argument("--media-root", default="/mnt/mydatab/pronounce_media")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    ol, written, skipped_phrase = extract(args.mdd, args.media_root, args.dry_run)
    print(f"[extract] word clips={len(ol)}, files written={written}, phrases skipped={skipped_phrase}", flush=True)
    if not ol:
        print("[error] no clips extracted", file=sys.stderr)
        return 1

    conn = connect()
    cur = conn.cursor(pymysql.cursors.DictCursor)
    try:
        cur.execute("SELECT id, rel_path, source, accent FROM audio")
        audios = cur.fetchall()
        by_rel = {a["rel_path"]: a["id"] for a in audios}
        id_meta = {a["id"]: a for a in audios}

        # 1) 批量登记新增的 openlearner 音频
        missing = [(rel, "openlearner", acc, "word")
                   for (_, acc), rel in ol.items() if rel not in by_rel]
        if not args.dry_run and missing:
            for i in range(0, len(missing), 1000):
                cur.executemany(
                    "INSERT IGNORE INTO audio(rel_path,source,accent,kind) VALUES(%s,%s,%s,%s)",
                    missing[i:i + 1000])
            conn.commit()
            print(f"[audio] inserted {len(missing)} rows", flush=True)
            cur.execute("SELECT id, rel_path FROM audio WHERE source='openlearner'")
            by_rel.update({a["rel_path"]: a["id"] for a in cur.fetchall()})

        ol_ids = {(w, acc): by_rel[rel] for (w, acc), rel in ol.items() if rel in by_rel}

        # 2) 收集 word-atlas 的对应音频：优先使用 word 表当前外键，再由路径补齐
        wa_ids = {}
        cur.execute(
            "SELECT w.word, w.uk_audio_id, w.us_audio_id "
            "FROM word w JOIN audio a ON a.id=w.uk_audio_id WHERE a.source='wordatlas'")
        for r in cur.fetchall():
            wa_ids[(r["word"].lower(), "uk")] = r["uk_audio_id"]
        cur.execute(
            "SELECT w.word, w.uk_audio_id, w.us_audio_id "
            "FROM word w JOIN audio a ON a.id=w.us_audio_id WHERE a.source='wordatlas'")
        for r in cur.fetchall():
            wa_ids[(r["word"].lower(), "us")] = r["us_audio_id"]
        for a in audios:
            if a["source"] != "wordatlas":
                continue
            m = re.match(r"wordatlas/audio/(uk|us)/([a-z0-9._-]+)\.mp3\Z", a["rel_path"])
            if not m:
                continue
            acc, stem = m.group(1), m.group(2)
            if stem.startswith("ex/"):
                continue
            for candidate in {stem, stem.replace("-", " "), stem.replace(".", " ")}:
                wa_ids.setdefault((candidate, acc), a["id"])
        print(f"[wordatlas] mapped {len(wa_ids)} (word, accent) pairs", flush=True)

        # 3) 按优先级重排 word 表外键
        cur.execute("SELECT id, word, uk_audio_id, us_audio_id FROM word")
        words = cur.fetchall()
        updates = []
        for w in words:
            term = w["word"].lower()
            new_uk = ol_ids.get((term, "uk")) or wa_ids.get((term, "uk")) or w["uk_audio_id"]
            new_us = ol_ids.get((term, "us")) or wa_ids.get((term, "us")) or w["us_audio_id"]
            if new_uk != w["uk_audio_id"] or new_us != w["us_audio_id"]:
                updates.append((new_uk, new_us, w["id"]))
        if not args.dry_run and updates:
            for i in range(0, len(updates), 1000):
                cur.executemany(
                    "UPDATE word SET uk_audio_id=%s, us_audio_id=%s WHERE id=%s",
                    updates[i:i + 1000])
            conn.commit()
        print(f"[word] rows updated={len(updates)} / {len(words)}", flush=True)

        # 4) 统计最终来源覆盖
        cur.execute(
            "SELECT a.source, COUNT(DISTINCT w.id) AS n FROM word w "
            "JOIN audio a ON a.id=w.uk_audio_id OR a.id=w.us_audio_id GROUP BY a.source")
        dist = {r["source"]: r["n"] for r in cur.fetchall()}
        cur.execute("SELECT COUNT(*) AS n FROM word WHERE uk_audio_id IS NULL AND us_audio_id IS NULL")
        no_audio = cur.fetchone()["n"]
        print(f"[coverage] {dist}, no_audio={no_audio}", flush=True)

        cur.execute(
            "SELECT w.word, uk.rel_path AS uk_rel, us.rel_path AS us_rel "
            "FROM word w LEFT JOIN audio uk ON w.uk_audio_id=uk.id "
            "LEFT JOIN audio us ON w.us_audio_id=us.id "
            "WHERE w.word IN ('for','has','math','apple','hello','water','abandon','zongzi')")
        for r in cur.fetchall():
            print(f"  {r['word']:9s} uk={r['uk_rel']}  us={r['us_rel']}", flush=True)
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
