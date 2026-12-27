#!/usr/bin/env python3
"""把合并后的例句/短语种子导入 pronounce_svc.example 表（幂等）。

数据来源：word-atlas ex/ex2 + openlearner ph_* + 300 个常用习语（含补齐的中文释义/例句）。
音频文件不迁移，只按相对路径在 audio 表补登记；难度档位（入门/初中/高中/四级/六级/进阶）
作为普通列存于 example 表，接口按表内档位返回，不在请求时计算。

用法（53 宿主执行）：
  python3 scripts/import_examples.py --seed /home/sos/openlearner_work/examples_build/example_seed.json
  python3 scripts/import_examples.py --dry-run
"""
import argparse
import collections
import json
import os
import sys

import pymysql

BANDS = ["入门", "初中", "高中", "四级", "六级", "进阶"]
BAND_RANK = {b: i + 1 for i, b in enumerate(BANDS)}
DEFAULT_MEDIA = "/mnt/mydatab/pronounce_media"


def connect():
    return pymysql.connect(
        host=os.environ.get("MYSQL_HOST", "172.17.0.1"),
        port=int(os.environ.get("MYSQL_PORT", "3306")),
        user=os.environ.get("MYSQL_USER", "root"),
        password=os.environ.get("MYSQL_PASSWORD", "qwe123"),
        database=os.environ.get("MYSQL_DB", "pronounce_svc"),
        charset="utf8mb4",
    )


DDL = """
CREATE TABLE IF NOT EXISTS example (
  id INT UNSIGNED NOT NULL AUTO_INCREMENT,
  pk VARCHAR(128) COLLATE utf8mb4_unicode_ci NOT NULL,
  kind VARCHAR(16) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'sentence',
  source VARCHAR(32) COLLATE utf8mb4_unicode_ci NOT NULL,
  text_en TEXT COLLATE utf8mb4_unicode_ci NOT NULL,
  text_zh TEXT COLLATE utf8mb4_unicode_ci,
  example_en TEXT COLLATE utf8mb4_unicode_ci,
  example_zh TEXT COLLATE utf8mb4_unicode_ci,
  band VARCHAR(16) COLLATE utf8mb4_unicode_ci NOT NULL,
  band_rank TINYINT UNSIGNED NOT NULL DEFAULT 4,
  cefr VARCHAR(4) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '',
  cefr_rank TINYINT UNSIGNED NOT NULL DEFAULT 0,
  cefr_source VARCHAR(16) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '',
  headword_cefr VARCHAR(4) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '',
  uk_audio_id INT UNSIGNED DEFAULT NULL,
  us_audio_id INT UNSIGNED DEFAULT NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_pk (pk),
  KEY idx_band (band_rank, band),
  KEY idx_cefr (cefr_rank, cefr),
  KEY idx_source (source),
  KEY idx_kind (kind)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", default="/home/sos/openlearner_work/examples_build/example_seed.json")
    ap.add_argument("--media-root", default=DEFAULT_MEDIA)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    rows = json.load(open(args.seed, encoding="utf-8"))
    print(f"[seed] rows={len(rows)}", flush=True)

    # 校验音频文件确实存在，收集需要补登记的 rel_path
    valid, audio_meta, missing = [], {}, collections.Counter()
    for r in rows:
        rels = [r.get("rel"), r.get("uk_rel"), r.get("us_rel")]
        rels = [x for x in rels if x]
        if not rels:
            missing["no_rel"] += 1
            continue
        present = [x for x in rels if os.path.isfile(os.path.join(args.media_root, x))]
        if not present:
            missing[r["source"]] += 1
            continue
        r = dict(r)
        r["rel_ok"] = present
        valid.append(r)
        for x in present:
            base = os.path.basename(x)
            accent = "uk" if "/uk/" in x else ("us" if "/us/" in x else "")
            src = r["source"]
            audio_meta[x] = (src, accent, "example")
    print(f"[files] valid={len(valid)} missing={dict(missing)} audio_refs={len(audio_meta)}", flush=True)
    if not valid:
        print("[error] no valid rows", file=sys.stderr)
        return 1

    if args.dry_run:
        print("[dry-run] no DB writes", flush=True)
        return 0

    conn = connect()
    cur = conn.cursor(pymysql.cursors.DictCursor)
    try:
        cur.execute(DDL)
        cur.execute("SHOW COLUMNS FROM example LIKE 'cefr'")
        if not cur.fetchone():
            cur.execute("ALTER TABLE example ADD COLUMN cefr VARCHAR(4) NOT NULL DEFAULT '' "
                        "AFTER band_rank, ADD COLUMN cefr_rank TINYINT UNSIGNED NOT NULL DEFAULT 0 "
                        "AFTER cefr, ADD COLUMN cefr_source VARCHAR(16) NOT NULL DEFAULT '' "
                        "AFTER cefr_rank, ADD COLUMN headword_cefr VARCHAR(4) NOT NULL DEFAULT '' "
                        "AFTER cefr_source, ADD KEY idx_cefr (cefr_rank, cefr)")
            conn.commit()
            print("[migrate] added cefr / cefr_rank / cefr_source / headword_cefr", flush=True)
        cur.execute("SHOW COLUMNS FROM example LIKE 'headword_cefr'")
        if not cur.fetchone():
            cur.execute("ALTER TABLE example ADD COLUMN headword_cefr VARCHAR(4) NOT NULL DEFAULT '' "
                        "AFTER cefr_source")
            conn.commit()
            print("[migrate] added headword_cefr", flush=True)
        conn.commit()
        cur.execute("SELECT id, rel_path FROM audio")
        by_rel = {a["rel_path"]: a["id"] for a in cur.fetchall()}
        new_audio = [(rel, src, acc, kind) for rel, (src, acc, kind) in audio_meta.items()
                     if rel not in by_rel]
        if new_audio:
            for i in range(0, len(new_audio), 1000):
                cur.executemany(
                    "INSERT IGNORE INTO audio(rel_path,source,accent,kind) VALUES(%s,%s,%s,%s)",
                    new_audio[i:i + 1000])
            conn.commit()
            cur.execute("SELECT id, rel_path FROM audio")
            by_rel = {a["rel_path"]: a["id"] for a in cur.fetchall()}
        print(f"[audio] registered {len(new_audio)} new rows, total={len(by_rel)}", flush=True)

        data = []
        for r in valid:
            rels = r["rel_ok"]
            uk_rel = next((x for x in rels if "/uk/" in x), None)
            us_rel = next((x for x in rels if "/us/" in x), None)
            single_rel = next((x for x in rels if "/uk/" not in x and "/us/" not in x), None)
            uk_id = by_rel.get(uk_rel) or (by_rel.get(single_rel) if not us_rel else None)
            us_id = by_rel.get(us_rel) or (by_rel.get(single_rel) if not uk_rel else None)
            band = r["band"]
            cefr = r.get("cefr") or ""
            data.append((r["pk"], r["kind"], r["source"],
                         r["text_en"], r["text_zh"] or None,
                         r["example_en"] or None, r["example_zh"] or None,
                         band, BAND_RANK[band], cefr, r.get("cefr_rank") or 0,
                         r.get("cefr_source") or "", r.get("headword_cefr") or "", uk_id, us_id))
        sql = """INSERT INTO example
            (pk,kind,source,text_en,text_zh,example_en,example_zh,band,band_rank,
             cefr,cefr_rank,cefr_source,headword_cefr,uk_audio_id,us_audio_id)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON DUPLICATE KEY UPDATE kind=VALUES(kind),source=VALUES(source),
              text_en=VALUES(text_en),text_zh=VALUES(text_zh),
              example_en=VALUES(example_en),example_zh=VALUES(example_zh),
              band=VALUES(band),band_rank=VALUES(band_rank),
              cefr=VALUES(cefr),cefr_rank=VALUES(cefr_rank),cefr_source=VALUES(cefr_source),
              headword_cefr=VALUES(headword_cefr),
              uk_audio_id=VALUES(uk_audio_id),us_audio_id=VALUES(us_audio_id)"""
        for i in range(0, len(data), 500):
            cur.executemany(sql, data[i:i + 500])
        conn.commit()
        cur.execute("SELECT COUNT(*) AS n FROM example")
        n = cur.fetchone()["n"]
        cur.execute("SELECT band, band_rank, COUNT(*) AS n FROM example GROUP BY band, band_rank ORDER BY band_rank")
        dist = [(x["band"], x["n"]) for x in cur.fetchall()]
        cur.execute("SELECT cefr, COUNT(*) AS n FROM example GROUP BY cefr, cefr_rank ORDER BY cefr_rank")
        cefr_dist = [(x["cefr"], x["n"]) for x in cur.fetchall()]
        cur.execute("SELECT source, COUNT(*) AS n FROM example GROUP BY source")
        src_dist = [(x["source"], x["n"]) for x in cur.fetchall()]
        print(f"[example] total={n} bands={dist} cefr={cefr_dist} sources={src_dist}", flush=True)
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
