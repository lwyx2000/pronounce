"""MySQL + Redis 词库数据层（pronounce-svc 底层）。

表结构：
  word(id, word, uk_phonetic, us_phonetic, meaning, image_id, uk_audio_id, us_audio_id,
       ex_audio_id, ex2_audio_id, source)
  phrase(id, phrase, meaning, source)
  audio(id, rel_path, source, accent, kind)
  image(id, rel_path, source)
  dict(id, name, category, book_count, loaded)
  dict_entry(dict_id, entry_type=word|phrase, entry_id)
  example(pk, kind, source, text_en, text_zh, example_en, example_zh,
          band, band_rank, cefr, cefr_rank, cefr_source, uk_audio_id, us_audio_id)

启动时从 MySQL 全量灌入 Redis（psvc: 前缀），查询优先 Redis，miss 时单条回查 MySQL 并回填。
媒体文件全部在容器外宿主目录 /mnt/mydatab/pronounce_media，bind mount 到 /data/media，
数据库只存相对路径（如 wordatlas/audio/uk/abandon.mp3、wordatlas/img/abandon.webp）。
"""
import json
import os
import time

import pymysql
import redis

MYSQL_HOST = os.environ.get("MYSQL_HOST", "172.17.0.1")
MYSQL_PORT = int(os.environ.get("MYSQL_PORT", "3306"))
MYSQL_USER = os.environ.get("MYSQL_USER", "root")
MYSQL_PASSWORD = os.environ.get("MYSQL_PASSWORD", "qwe123")
MYSQL_DB = os.environ.get("MYSQL_DB", "pronounce_svc")

REDIS_HOST = os.environ.get("REDIS_HOST", "172.17.0.1")
REDIS_PORT = int(os.environ.get("REDIS_PORT", "6379"))
REDIS_DB = int(os.environ.get("REDIS_DB", "0"))
PREFIX = os.environ.get("REDIS_PREFIX", "psvc:")

MEDIA_DIR = os.environ.get("MEDIA_DIR", "/data/media")

_r = None
_ready = False
_mysql_ready = False
_redis_ready = False
_word_count = 0
_examples = []          # 全量例句元数据缓存（pk -> band/source/kind/音频外键）
_examples_by_pk = {}
_examples_by_audio = {}  # audio_id -> example 行（供 /api/pronounce 按例句朗读外键带出文本）


def _redis():
    global _r
    if _r is None:
        _r = redis.Redis(host=REDIS_HOST, port=REDIS_PORT, db=REDIS_DB,
                         decode_responses=True, socket_connect_timeout=3,
                         socket_timeout=5, health_check_interval=30)
    return _r


def _mysql():
    return pymysql.connect(host=MYSQL_HOST, port=MYSQL_PORT, user=MYSQL_USER,
                           password=MYSQL_PASSWORD, database=MYSQL_DB,
                           charset="utf8mb4", connect_timeout=5,
                           cursorclass=pymysql.cursors.DictCursor)


def ready():
    return _ready


def mysql_ready():
    return _mysql_ready


def redis_ready():
    return _redis_ready


def word_count():
    return _word_count


def _hset_word(pipe, w):
    key = f"{PREFIX}w:{w['word']}"
    pipe.hset(key, mapping={
        "id": w["id"],
        "uk_phonetic": w.get("uk_phonetic") or "",
        "us_phonetic": w.get("us_phonetic") or "",
        "meaning": w.get("meaning") or "",
        "en_definition": w.get("en_definition") or "",
        "image_id": w.get("image_id") or 0,
        "uk_audio_id": w.get("uk_audio_id") or 0,
        "us_audio_id": w.get("us_audio_id") or 0,
        "ex_audio_id": w.get("ex_audio_id") or 0,
        "ex2_audio_id": w.get("ex2_audio_id") or 0,
        "source": w.get("source") or "",
    })


def _row_to_word(r):
    return {
        "id": r["id"], "word": r["word"],
        "uk_phonetic": r.get("uk_phonetic") or "",
        "us_phonetic": r.get("us_phonetic") or "",
        "meaning": r.get("meaning") or "",
        "en_definition": r.get("en_definition") or "",
        "image_id": r.get("image_id") or 0,
        "uk_audio_id": r.get("uk_audio_id") or 0,
        "us_audio_id": r.get("us_audio_id") or 0,
        "ex_audio_id": r.get("ex_audio_id") or 0,
        "ex2_audio_id": r.get("ex2_audio_id") or 0,
        "source": r.get("source") or "",
    }


def init():
    """启动加载：MySQL → Redis 全量同步 + 一致性校验。"""
    global _ready, _mysql_ready, _redis_ready, _word_count, _examples, _examples_by_pk, _examples_by_audio
    t0 = time.time()
    try:
        conn = _mysql()
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) AS n FROM word")
        _word_count = cur.fetchone()["n"]
        try:
            cur.execute(
                "SELECT pk,kind,source,text_en,text_zh,example_en,example_zh,"
                "band,band_rank,cefr,cefr_rank,cefr_source,headword_cefr,uk_audio_id,us_audio_id "
                "FROM example ORDER BY pk")
            _examples = [dict(x) for x in cur.fetchall()]
            _examples_by_pk = {e["pk"]: e for e in _examples}
            _examples_by_audio = {}
            for e in _examples:
                for aid in (e.get("uk_audio_id"), e.get("us_audio_id")):
                    if aid and int(aid) not in _examples_by_audio:
                        _examples_by_audio[int(aid)] = e
        except Exception as e:  # noqa: BLE001
            print("[lexicon] example table unavailable:", e, flush=True)
            _examples, _examples_by_pk, _examples_by_audio = [], {}, {}
        conn.close()
        _mysql_ready = True
    except Exception as e:  # noqa: BLE001
        print("[lexicon] MySQL unavailable:", e, flush=True)
        _mysql_ready = False

    if not _mysql_ready:
        _ready = False
        return False

    try:
        r = _redis()
        r.ping()
        _redis_ready = True
    except Exception as e:  # noqa: BLE001
        print("[lexicon] Redis unavailable:", e, flush=True)
        _redis_ready = False

    if _redis_ready:
        try:
            # 幂等清理旧前缀键，避免重导后残留
            for pat in (f"{PREFIX}w:*", f"{PREFIX}audio:*", f"{PREFIX}image:*",
                        f"{PREFIX}dict:*", f"{PREFIX}pfx:*", f"{PREFIX}dicts", f"{PREFIX}meta:*",
                        f"{PREFIX}ex:*"):
                p = r.pipeline(transaction=False)
                for k in r.scan_iter(match=pat, count=2000):
                    p.delete(k)
                p.execute()
            conn = _mysql()
            cur = conn.cursor()
            pipe = r.pipeline(transaction=False)
            # 词库清单
            cur.execute("SELECT id,name FROM dict")
            dicts = cur.fetchall()
            for d in dicts:
                pipe.sadd(f"{PREFIX}dicts", d["name"])
                pipe.delete(f"{PREFIX}dict:{d['name']}")
            # 音频/插画相对路径
            cur.execute("SELECT id,rel_path FROM audio")
            for a in cur.fetchall():
                pipe.set(f"{PREFIX}audio:{a['id']}", a["rel_path"])
                pipe.set(f"{PREFIX}audio:path:{a['rel_path']}", a["id"])
            cur.execute("SELECT id,rel_path FROM image")
            for i in cur.fetchall():
                pipe.set(f"{PREFIX}image:{i['id']}", i["rel_path"])
            # 词库详情（只存 entry_type + entry_id 主键引用）
            cur.execute("SELECT d.name AS dict_name, de.entry_type, de.entry_id FROM dict_entry de JOIN dict d ON d.id=de.dict_id")
            for row in cur:
                pipe.sadd(f"{PREFIX}dict:{row['dict_name']}", f"{row['entry_type']}:{row['entry_id']}")
            pipe.execute()

            # 单词（Hash）+ 前两字母前缀索引（替代全 keyspace SCAN）
            cur.execute("SELECT id,word,uk_phonetic,us_phonetic,meaning,en_definition,image_id,uk_audio_id,us_audio_id,ex_audio_id,ex2_audio_id,source FROM word")
            pipe = r.pipeline(transaction=False)
            n = 0
            for w in cur:
                _hset_word(pipe, w)
                if len(w["word"]) >= 2:
                    pipe.sadd(f"{PREFIX}pfx:{w['word'][:2]}", w["word"])
                n += 1
                if n % 3000 == 0:
                    pipe.execute()
                    pipe = r.pipeline(transaction=False)
            pipe.set(f"{PREFIX}meta:word_count", n)
            pipe.execute()

            # 例句/短语音频（example 表）：按 pk 存 Hash
            ex_rows = _examples
            pipe = r.pipeline(transaction=False)
            for e in ex_rows:
                pipe.hset(f"{PREFIX}ex:{e['pk']}", mapping={
                    "pk": e["pk"], "kind": e["kind"] or "", "source": e["source"] or "",
                    "text_en": e["text_en"] or "", "text_zh": e["text_zh"] or "",
                    "example_en": e["example_en"] or "", "example_zh": e["example_zh"] or "",
                    "band": e["band"] or "", "band_rank": e["band_rank"] or 0,
                    "cefr": e.get("cefr") or "", "cefr_rank": e.get("cefr_rank") or 0,
                    "cefr_source": e.get("cefr_source") or "",
                    "headword_cefr": e.get("headword_cefr") or "",
                    "uk_audio_id": e["uk_audio_id"] or 0, "us_audio_id": e["us_audio_id"] or 0,
                })
                if len(pipe) >= 3000:
                    pipe.execute()
                    pipe = r.pipeline(transaction=False)
            pipe.set(f"{PREFIX}meta:example_count", len(ex_rows))
            pipe.execute()
            conn.close()
            _examples = ex_rows
            _examples_by_pk = {e["pk"]: e for e in ex_rows}

            # 一致性校验
            ok = (r.scard(f"{PREFIX}dicts") == len(dicts)
                  and int(r.get(f"{PREFIX}meta:word_count") or 0) == n
                  and r.exists(f"{PREFIX}w:abandon") == 1)
            _ready = ok
            print(f"[lexicon] loaded Redis: words={n} dicts={len(dicts)} examples={len(ex_rows)} ok={ok} in {time.time()-t0:.1f}s", flush=True)
        except Exception as e:  # noqa: BLE001
            print("[lexicon] Redis load failed:", e, flush=True)
            _ready = False
    else:
        _ready = True
        print("[lexicon] MySQL-only mode (Redis unavailable)", flush=True)
    return _ready


# ---------------- 查询 ----------------
def get_word(word):
    w = (word or "").strip().lower()
    if not w:
        return None
    if _redis_ready:
        try:
            h = _redis().hgetall(f"{PREFIX}w:{w}")
            if h:
                return {
                    "id": int(h.get("id") or 0), "word": w,
                    "uk_phonetic": h.get("uk_phonetic") or "",
                    "us_phonetic": h.get("us_phonetic") or "",
                    "meaning": h.get("meaning") or "",
                    "en_definition": h.get("en_definition") or "",
                    "image_id": int(h.get("image_id") or 0),
                    "uk_audio_id": int(h.get("uk_audio_id") or 0),
                    "us_audio_id": int(h.get("us_audio_id") or 0),
                    "ex_audio_id": int(h.get("ex_audio_id") or 0),
                    "ex2_audio_id": int(h.get("ex2_audio_id") or 0),
                    "source": h.get("source") or "",
                }
        except Exception as e:  # noqa: BLE001
            print("[lexicon] Redis get failed:", w, e, flush=True)
    try:
        conn = _mysql()
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM word WHERE word=%s", (w,))
            row = cur.fetchone()
        conn.close()
        if row:
            rec = _row_to_word(row)
            if _redis_ready:
                try:
                    p = _redis().pipeline(transaction=False)
                    _hset_word(p, rec)
                    p.execute()
                except Exception:  # noqa
                    pass
            return rec
    except Exception as e:  # noqa: BLE001
        print("[lexicon] MySQL get failed:", w, e, flush=True)
    return None


def ensure_word(word, source="runtime"):
    """按需插入未知单词（运行时有道 TTS 落盘后保留 word 记录）。"""
    global _word_count
    w = (word or "").strip().lower()
    if not w:
        return None
    cur = get_word(w)
    if cur:
        return cur
    try:
        conn = _mysql()
        with conn.cursor() as cur2:
            n = cur2.execute("INSERT IGNORE INTO word(word,source) VALUES(%s,%s)", (w, source))
            conn.commit()
            cur2.execute("SELECT * FROM word WHERE word=%s", (w,))
            row = cur2.fetchone()
        conn.close()
        if row:
            if n:
                _word_count += 1
            rec = _row_to_word(row)
            if _redis_ready:
                p = _redis().pipeline(transaction=False)
                _hset_word(p, rec)
                if len(w) >= 2:
                    p.sadd(f"{PREFIX}pfx:{w[:2]}", w)
                p.execute()
            return rec
    except Exception as e:  # noqa: BLE001
        print("[lexicon] ensure_word failed:", w, e, flush=True)
    return None


def get_audio_rel(audio_id):
    if not audio_id:
        return None
    if _redis_ready:
        try:
            v = _redis().get(f"{PREFIX}audio:{audio_id}")
            if v:
                return v
        except Exception:  # noqa
            pass
    try:
        conn = _mysql()
        with conn.cursor() as cur:
            cur.execute("SELECT rel_path FROM audio WHERE id=%s", (audio_id,))
            row = cur.fetchone()
        conn.close()
        if row:
            if _redis_ready:
                _redis().set(f"{PREFIX}audio:{audio_id}", row["rel_path"])
            return row["rel_path"]
    except Exception as e:  # noqa: BLE001
        print("[lexicon] get_audio_rel failed:", audio_id, e, flush=True)
    return None


def get_image_rel(image_id):
    if not image_id:
        return None
    if _redis_ready:
        try:
            v = _redis().get(f"{PREFIX}image:{image_id}")
            if v:
                return v
        except Exception:  # noqa
            pass
    try:
        conn = _mysql()
        with conn.cursor() as cur:
            cur.execute("SELECT rel_path FROM image WHERE id=%s", (image_id,))
            row = cur.fetchone()
        conn.close()
        if row:
            if _redis_ready:
                _redis().set(f"{PREFIX}image:{image_id}", row["rel_path"])
            return row["rel_path"]
    except Exception as e:  # noqa: BLE001
        print("[lexicon] get_image_rel failed:", image_id, e, flush=True)
    return None


def audio_id_by_rel(rel_path):
    if not rel_path:
        return None
    if _redis_ready:
        try:
            v = _redis().get(f"{PREFIX}audio:path:{rel_path}")
            return int(v) if v else None
        except Exception:  # noqa
            pass
    try:
        conn = _mysql()
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM audio WHERE rel_path=%s", (rel_path,))
            row = cur.fetchone()
        conn.close()
        return row["id"] if row else None
    except Exception:  # noqa
        return None


def find_audio_by_filename(fname):
    """兼容旧路由 /audio/<basename>：按文件名反查媒体相对路径。"""
    fname = os.path.basename(fname or "")
    if not fname:
        return None
    for prefix in ("audio/legacy/", "audio/youdao/", "audio/dictionaryapi/"):
        rel = prefix + fname
        if audio_id_by_rel(rel):
            return rel
    try:
        conn = _mysql()
        with conn.cursor() as cur:
            cur.execute("SELECT rel_path FROM audio WHERE rel_path LIKE %s LIMIT 1", (f"%/{fname}",))
            row = cur.fetchone()
        conn.close()
        return row["rel_path"] if row else None
    except Exception as e:  # noqa: BLE001
        print("[lexicon] find_audio_by_filename failed:", fname, e, flush=True)
        return None


def register_audio(rel_path, source, accent="", kind="word"):
    """有道 TTS 等新音频落盘后登记发音表，返回 audio.id。"""
    aid = audio_id_by_rel(rel_path)
    if aid:
        return aid
    try:
        conn = _mysql()
        with conn.cursor() as cur:
            cur.execute("INSERT IGNORE INTO audio(rel_path,source,accent,kind) VALUES(%s,%s,%s,%s)",
                        (rel_path, source, accent, kind))
            conn.commit()
            cur.execute("SELECT id FROM audio WHERE rel_path=%s", (rel_path,))
            row = cur.fetchone()
        conn.close()
        if row:
            aid = row["id"]
            if _redis_ready:
                p = _redis().pipeline(transaction=False)
                p.set(f"{PREFIX}audio:{aid}", rel_path)
                p.set(f"{PREFIX}audio:path:{rel_path}", aid)
                p.execute()
            return aid
    except Exception as e:  # noqa: BLE001
        print("[lexicon] register_audio failed:", rel_path, e, flush=True)
    return None


def link_word_audio(word_id, accent, audio_id):
    """把发音表主键挂到 word 表的 uk_audio_id / us_audio_id。"""
    col = "us_audio_id" if accent == "us" else "uk_audio_id"
    try:
        conn = _mysql()
        with conn.cursor() as cur:
            cur.execute(f"UPDATE word SET {col}=%s WHERE id=%s", (audio_id, word_id))
            conn.commit()
        conn.close()
    except Exception as e:  # noqa: BLE001
        print("[lexicon] link_word_audio failed:", word_id, e, flush=True)


def link_word_audio_by_word(word, accent, audio_id):
    """按词名更新 word 表与 Redis 哈希中的音频外键。"""
    col = "us_audio_id" if accent == "us" else "uk_audio_id"
    try:
        conn = _mysql()
        with conn.cursor() as cur:
            cur.execute(f"UPDATE word SET {col}=%s WHERE word=%s", (audio_id, word))
            conn.commit()
        conn.close()
        if _redis_ready:
            _redis().hset(f"{PREFIX}w:{word}", col, audio_id)
    except Exception as e:  # noqa: BLE001
        print("[lexicon] link_word_audio_by_word failed:", word, e, flush=True)


def cached_audio_count():
    try:
        conn = _mysql()
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM word WHERE uk_audio_id IS NOT NULL OR us_audio_id IS NOT NULL")
            n = cur.fetchone()["n"]
        conn.close()
        return n
    except Exception as e:  # noqa: BLE001
        print("[lexicon] cached_audio_count failed:", e, flush=True)
        return 0


def available_dicts():
    if _redis_ready:
        try:
            return sorted(_redis().smembers(f"{PREFIX}dicts"))
        except Exception:  # noqa
            pass
    try:
        conn = _mysql()
        with conn.cursor() as cur:
            cur.execute("SELECT name FROM dict ORDER BY name")
            out = [r["name"] for r in cur.fetchall()]
        conn.close()
        return out
    except Exception as e:  # noqa: BLE001
        print("[lexicon] available_dicts failed:", e, flush=True)
        return []


def search(q, limit=30):
    """模糊搜索：q>=2 字符走 Redis 前两字母前缀索引，避免全 keyspace SCAN。"""
    q = (q or "").strip().lower()
    if not q:
        return []
    out, seen = [], set()
    # 前缀索引只覆盖前两字符为 a-z 的词；其它查询（含连字符/数字/撇号）回退 MySQL
    if _redis_ready and len(q) >= 2 and q[:2].isascii() and q[:2].isalpha():
        try:
            r = _redis()
            cands = r.smembers(f"{PREFIX}pfx:{q[:2]}")
            hits = [(0 if w.startswith(q) else 1, w) for w in cands if q in w]
            hits.sort(key=lambda x: (x[0], x[1]))
            if hits:
                pipe = r.pipeline(transaction=False)
                for _, w in hits[:limit]:
                    pipe.hget(f"{PREFIX}w:{w}", "meaning")
                vals = pipe.execute()
                for (_, w), h in zip(hits[:limit], vals):
                    out.append({"word": w, "translation": h or ""})
                return out
        except Exception as e:  # noqa: BLE001
            print("[lexicon] Redis search failed:", e, flush=True)
    try:
        conn = _mysql()
        with conn.cursor() as cur:
            cur.execute("SELECT word,meaning FROM word WHERE word LIKE %s "
                        "ORDER BY (word LIKE %s) DESC, word LIMIT %s",
                        (f"%{q}%", f"{q}%", limit))
            for r in cur.fetchall():
                if r["word"] not in seen:
                    seen.add(r["word"])
                    out.append({"word": r["word"], "translation": r.get("meaning") or ""})
        conn.close()
    except Exception as e:  # noqa: BLE001
        print("[lexicon] MySQL search failed:", e, flush=True)
    return out[:limit]


def dict_entries(name, kind="all", offset=0, limit=50):
    """按词库分页取词/短语（通过 dict_entry 主键引用联查）。"""
    try:
        conn = _mysql()
        with conn.cursor() as cur:
            cur.execute("SELECT id,name,category,book_count FROM dict WHERE name=%s", (name,))
            meta = cur.fetchone()
            if not meta:
                conn.close()
                return None
            cur.execute("SELECT de.entry_type, COUNT(*) AS n FROM dict_entry de "
                        "WHERE de.dict_id=%s GROUP BY de.entry_type", (meta["id"],))
            counts = {r["entry_type"]: r["n"] for r in cur.fetchall()}
            where = "de.dict_id=%s"
            args = [meta["id"]]
            if kind in ("word", "phrase"):
                where += " AND de.entry_type=%s"
                args.append(kind)
            args += [limit, offset]
            cur.execute(
                "SELECT de.entry_type, de.entry_id, "
                "COALESCE(w.word, p.phrase) AS term, COALESCE(w.meaning, p.meaning) AS meaning, "
                "w.uk_phonetic, w.us_phonetic, w.image_id, "
                "w.uk_audio_id, w.us_audio_id, w.ex_audio_id, w.ex2_audio_id "
                "FROM dict_entry de "
                "LEFT JOIN word w ON de.entry_type='word' AND w.id=de.entry_id "
                "LEFT JOIN phrase p ON de.entry_type='phrase' AND p.id=de.entry_id "
                f"WHERE {where} ORDER BY de.entry_type, de.entry_id LIMIT %s OFFSET %s", args)
            rows = cur.fetchall()
        conn.close()
        return {
            "dict": meta,
            "total": {"word": counts.get("word", 0), "phrase": counts.get("phrase", 0)},
            "offset": offset, "limit": limit, "entries": rows,
        }
    except Exception as e:  # noqa: BLE001
        print("[lexicon] dict_entries failed:", name, e, flush=True)
        return None


def translate(word):
    rec = get_word(word)
    return (rec or {}).get("meaning") or None


def phonetic_of(word, accent="uk"):
    rec = get_word(word)
    if not rec:
        return None
    v = rec["us_phonetic"] if accent == "us" else (rec["uk_phonetic"] or rec["us_phonetic"])
    return v or None


# ---------------- 例句 / 短语音频（example 表） ----------------
def example_count():
    return len(_examples_by_pk)


def get_example_by_audio(audio_id):
    """按例句朗读 audio_id 取对应 example 行（启动内存映射，零查询开销）。"""
    if not audio_id:
        return None
    return _examples_by_audio.get(int(audio_id))


def get_example(pk):
    """按主键取单条例句/短语（Redis Hash 优先，miss 回查 MySQL）。"""
    pk = (pk or "").strip()
    if not pk:
        return None
    if _redis_ready:
        try:
            h = _redis().hgetall(f"{PREFIX}ex:{pk}")
            if h:
                return {
                    "pk": pk, "kind": h.get("kind") or "", "source": h.get("source") or "",
                    "text_en": h.get("text_en") or "", "text_zh": h.get("text_zh") or "",
                    "example_en": h.get("example_en") or "", "example_zh": h.get("example_zh") or "",
                    "band": h.get("band") or "", "band_rank": int(h.get("band_rank") or 0),
                    "cefr": h.get("cefr") or "", "cefr_rank": int(h.get("cefr_rank") or 0),
                    "cefr_source": h.get("cefr_source") or "",
                    "headword_cefr": h.get("headword_cefr") or "",
                    "uk_audio_id": int(h.get("uk_audio_id") or 0),
                    "us_audio_id": int(h.get("us_audio_id") or 0),
                }
        except Exception as e:  # noqa: BLE001
            print("[lexicon] Redis get_example failed:", pk, e, flush=True)
    rec = _examples_by_pk.get(pk)
    if rec:
        return rec
    try:
        conn = _mysql()
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM example WHERE pk=%s", (pk,))
            row = cur.fetchone()
        conn.close()
        return dict(row) if row else None
    except Exception as e:  # noqa: BLE001
        print("[lexicon] MySQL get_example failed:", pk, e, flush=True)
    return None


def examples_index():
    """全量 pk -> 难度元信息映射（供前端一次缓存，按难度自选）。"""
    return {
        e["pk"]: {"band": e["band"], "rank": e["band_rank"],
                  "cefr": e.get("cefr") or "", "cefr_rank": e.get("cefr_rank") or 0,
                  "source": e["source"], "kind": e["kind"]}
        for e in _examples
    }


def list_examples(bands=None, sources=None, kinds=None, min_rank=None,
                  max_rank=None, cefrs=None, min_cefr_rank=None, max_cefr_rank=None,
                  offset=0, limit=100):
    """按国内档位 / CEFR / 来源 / 类型过滤分页，返回 (total, rows)。"""
    out = []
    for e in _examples:
        if bands and e["band"] not in bands:
            continue
        if cefrs and (e.get("cefr") or "") not in cefrs:
            continue
        if sources and e["source"] not in sources:
            continue
        if kinds and e["kind"] not in kinds:
            continue
        if min_rank is not None and (e["band_rank"] or 0) < min_rank:
            continue
        if max_rank is not None and (e["band_rank"] or 0) > max_rank:
            continue
        if min_cefr_rank is not None and (e.get("cefr_rank") or 0) < min_cefr_rank:
            continue
        if max_cefr_rank is not None and (e.get("cefr_rank") or 0) > max_cefr_rank:
            continue
        out.append(e)
    return len(out), out[offset:offset + limit]


def examples_stats():
    by_band, by_cefr, by_source, by_kind, by_cefr_source = {}, {}, {}, {}, {}
    for e in _examples:
        by_band[e["band"]] = by_band.get(e["band"], 0) + 1
        c = e.get("cefr") or "未知"
        by_cefr[c] = by_cefr.get(c, 0) + 1
        s = e.get("cefr_source") or "unknown"
        by_cefr_source[s] = by_cefr_source.get(s, 0) + 1
        by_source[e["source"]] = by_source.get(e["source"], 0) + 1
        by_kind[e["kind"]] = by_kind.get(e["kind"], 0) + 1
    return {"total": len(_examples), "by_band": by_band, "by_cefr": by_cefr,
            "by_cefr_source": by_cefr_source, "by_source": by_source,
            "by_kind": by_kind}
