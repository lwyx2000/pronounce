#!/usr/bin/env python3
"""Build English-to-English definitions for pronounce-svc word list.

Priority (user specified):
  1. eneko98/Oxford-Corpus            (oxford_corpus.json: word, pos, definitions)
  2. DevangMstryls/Oxford-English-Dictionary-41K-words (oedict.sql: word, meaning)
  3. cduica/Oxford-Dictionary-Json    (dicts.json: word, definition)
  4. Wiktionary (mhollingshead/open-dictionary: api/<a-z>/<prefix>.json)

Usage:
  python3 build_en_definitions.py --data DIR --words words.txt --out en_definitions.tsv \
      [--meanings word_hexmeaning.tsv]

--meanings is `word<TAB>HEX(chinese_meaning)` from MySQL; used to disambiguate
homographs such as `me` (pronoun "我") vs `Me` (abbr. Myalgic encephalomyelitis).

Output TSV: word<TAB>source<TAB>en_definition
"""
import argparse
import collections
import json
import re
import zipfile

POS_MAP = {
    "noun": "n.", "verb": "v.", "adjective": "adj.", "adverb": "adv.",
    "preposition": "prep.", "conjunction": "conj.", "pronoun": "pron.",
    "interjection": "int.", "determiner": "det.", "article": "art.",
    "abbreviation": "abbr.", "prefix": "prefix", "suffix": "suffix",
    "n": "n.", "v": "v.", "adj": "adj.", "adv": "adv.", "prep": "prep.",
    "conj": "conj.", "pron": "pron.", "int": "int.", "abbr": "abbr.",
}
CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
ETYM_RE = re.compile(r"\s*\[[a-z][^\]]*\]", re.I)  # [old english: ...], [latin ...]
HTML_RE = re.compile(r"<[^>]+>")
XREF_RE = re.compile(r"^(?:see(?: also)?|cf\.|\*|=)\b", re.I)
INFLECT_RE = re.compile(r"^\s*\((?:-[\w, \-]+|pl\.|sing\.|past|foll\.)[^)]*\)\s*", re.I)
SQL_ROW_RE = re.compile(
    r"^\((\d+), '[^']*', '((?:[^']|'')*)', '((?:[^']|'')*)'\)", re.M
)
# oedict.sql has multi-word Latin phrases wrapped across word/meaning columns:
#   ('\nA', 'cappella adj. & adv. ...') really means "a cappella", not headword "a".
OEDICT_HEAD_RE = re.compile(
    r"^(?:n|v|adj|adv|prep|conj|pron|int|abbr|symb|prefix|suffix|archit|naut|mus|"
    r"predic|colloq|hist|bot|zool|phys|chem|med|law|math|gram|usu|see|=|-)[\b. :]",
    re.I,
)
MAX_LEN = 480


MOJIBAKE = [
    ("â€”", "-"), ("â€“", "-"), ("â€‘", "-"),
    ("â€™", "'"), ("â€˜", "'"), ("â€œ", '"'), ("â€\x9d", '"'),
    ("â€¢", "-"), ("â€¦", "..."), ("Ã¯", "ï"), ("Ã©", "é"),
    ("Ã¨", "è"), ("Ã¡", "á"), ("Ã±", "ñ"), ("Â", ""),
]


def clean(s):
    if not s:
        return ""
    s = str(s)
    for bad, good in MOJIBAKE:
        s = s.replace(bad, good)
    # fix remaining mojibake from latin1-declared UTF-8 SQL dump
    if any(x in s for x in ("â€", "Ã", "Â")):
        try:
            s = s.encode("latin1").decode("utf-8")
        except Exception:
            pass
    s = s.replace("\r", " ").replace("\n", " ")
    s = HTML_RE.sub("", s)
    s = CTRL_RE.sub(" ", s)
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    s = s.replace("–", "-").replace("—", "-")
    s = ETYM_RE.sub("", s)
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"\s+([,.;:])", r"\1", s)
    s = re.sub(r"[.;,]\s*;", ";", s)
    # oedict uses em-dash before POS blocks ("-v. ... -n. ...")
    s = re.sub(r"\s*-(n|v|adj|adv|prep|conj|pron|int|abbr)\.", r"; \1.", s)
    s = re.sub(r"^;\s*", "", s)
    s = re.sub(r"[.;,]\s*;", ";", s)
    return s


def truncate(s, limit=MAX_LEN):
    if len(s) <= limit:
        return s
    cut = s[:limit]
    m = list(re.finditer(r"[.;!?]", cut))
    if m and m[-1].end() >= limit * 0.55:
        return cut[:m[-1].end()].strip()
    return cut.rsplit(" ", 1)[0].rstrip(",;: ") + "..."


def join_parts(pos, items, limit=3):
    out = []
    for it in items:
        it = clean(it)
        if not it:
            continue
        out.append(it)
        if len(out) >= limit:
            break
    if not out:
        return ""
    body = "; ".join(out)
    body = INFLECT_RE.sub("", body).strip()
    body = re.sub(r"[.;,]\s*;", ";", body)
    return f"{pos} {body}" if pos else body


def _dedup(items):
    seen, out = set(), []
    for x in items:
        t = truncate(x)
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return out


def load_oxford_corpus(path):
    data = json.load(open(path, encoding="utf-8"))
    out = collections.defaultdict(list)
    for row in data:
        w = (row.get("word") or "").strip().lower()
        if not w:
            continue
        raw_pos = (row.get("pos") or "").lower()
        if raw_pos == "symb":  # 'In' = Indium, must not shadow preposition 'in'
            continue
        pos = POS_MAP.get(raw_pos, "")
        text = join_parts(pos, row.get("definitions") or [], limit=2)
        if text and not XREF_RE.match(text):
            out[w].append(text)
    return {w: _dedup(v) for w, v in out.items()}


def load_oedict_sql(path):
    txt = open(path, encoding="utf-8", errors="replace").read()
    out = collections.defaultdict(list)
    for m in SQL_ROW_RE.finditer(txt):
        w = m.group(2).replace("''", "'")
        w = re.sub(r"^(?:\\r\\n|\\n|\\r)+", "", w).strip().lower()
        meaning = clean(m.group(3).replace("''", "'"))
        # skip wrapped multi-word headwords whose continuation landed in `meaning`,
        # and chemical symbol rows ('In' = Indium, must not shadow preposition 'in')
        if (w and meaning and not XREF_RE.match(meaning)
                and not meaning.startswith("symb.")
                and (OEDICT_HEAD_RE.match(meaning) or meaning.startswith("-"))):
            out[w].append(meaning)
    return {w: _dedup(v) for w, v in out.items()}


def load_dicts_json(path):
    data = json.load(open(path, encoding="utf-8"))
    out = collections.defaultdict(list)
    for row in data:
        w = (row.get("word") or "").strip().lower()
        d = clean(row.get("definition") or "")
        if w and d and not XREF_RE.match(d):
            out[w].append(d)
    return {w: _dedup(v)[:3] for w, v in out.items()}


def load_wiktionary(path):
    z = zipfile.ZipFile(path)
    out = {}
    for name in z.namelist():
        if not (name.startswith("open-dictionary-main/api/") and name.endswith(".json")):
            continue
        if name.endswith("/valid_words.json"):
            continue
        try:
            data = json.loads(z.read(name))
        except Exception:
            continue
        for w, entry in data.items():
            w = (w or "").strip().lower()
            if not w or not isinstance(entry, dict):
                continue
            chunks = []
            for ety in entry.get("etymologies") or []:
                for pos in ety.get("partsOfSpeech") or []:
                    tag = POS_MAP.get((pos.get("partOfSpeech") or "").lower(), "")
                    senses = [s.get("sense") or "" for s in (pos.get("senses") or [])]
                    text = join_parts(tag, senses, limit=2)
                    if text:
                        chunks.append(text)
                    if len(chunks) >= 2:
                        break
                if len(chunks) >= 2:
                    break
            if chunks:
                out.setdefault(w, []).extend(_dedup([" / ".join(chunks)]))
    return out


ABBR_RE = re.compile(r"^(?:abbr|symb)\.")
ZH_ABBR_RE = re.compile(r"(?:abbr\.|缩写|简称|\(\=|（=)")
META_RE = re.compile(
    r"(?:alternative letter-case form of|alternative form of|plural of|"
    r"abbreviation of|initialism of|short for|see also)", re.I
)


def load_meanings(path):
    if not path:
        return {}
    out = {}
    for line in open(path, encoding="utf-8"):
        parts = line.rstrip("\n").split("\t", 1)
        if len(parts) == 2:
            try:
                out[parts[0].strip().lower()] = bytes.fromhex(parts[1]).decode("utf-8")
            except Exception:
                pass
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--words", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--meanings", default="")
    args = ap.parse_args()

    import os
    d = args.data
    ours = [x.strip().lower() for x in open(args.words, encoding="utf-8") if x.strip()]
    zh = load_meanings(args.meanings)
    sources = [
        ("oxford_corpus", os.path.join(d, "oxford_corpus.json"), load_oxford_corpus),
        ("oedict", os.path.join(d, "oedict.sql"), load_oedict_sql),
        ("dicts_json", os.path.join(d, "dicts.json"), load_dicts_json),
        ("wiktionary", os.path.join(d, "open-dictionary.zip"), load_wiktionary),
    ]
    candidates = collections.defaultdict(list)
    for rank, (name, path, fn) in enumerate(sources):
        mapping = fn(path)
        for w in ours:
            for idx, text in enumerate(mapping.get(w, [])[:4]):
                candidates[w].append((rank, idx, name, text))
        print(f"{name}: dict={len(mapping)} words_with_candidates="
              f"{sum(1 for w in ours if mapping.get(w))}", flush=True)

    merged = {}
    stats = collections.Counter()
    for w in ours:
        cands = candidates.get(w)
        if not cands:
            continue
        zh_text = zh.get(w, "")
        # if the Chinese meaning is an abbreviation, prefer abbr. definitions;
        # otherwise strongly avoid abbr./symb. entries (me/it/he/us/who/cap/...).
        zh_abbr = bool(zh_text and zh_text != "?" and ZH_ABBR_RE.search(zh_text))
        zh_known = bool(zh_text and zh_text != "?")

        def score(c):
            rank, idx, _name, text = c
            is_abbr = bool(ABBR_RE.match(text))
            # only the leading sense block decides whether this is a meta cross-reference
            is_meta = bool(META_RE.search(text.split(" / ")[0]))
            s = rank * 100 + idx
            if is_meta:
                s += 20000  # Wiktionary meta cross-reference, never better than a real definition
            if zh_known:
                if is_abbr and not zh_abbr:
                    s += 10000
                elif not is_abbr and zh_abbr:
                    s += 1000
            return s

        rank, _idx, name, text = min(cands, key=score)
        merged[w] = (name, text)
        stats[name] += 1

    with open(args.out, "w", encoding="utf-8", newline="\n") as f:
        for w in ours:
            if w in merged:
                src, text = merged[w]
                f.write(f"{w}\t{src}\t{text}\n")
    print("written:", len(merged), "/", len(ours), "missing:", len(ours) - len(merged))
    print("by source:", dict(stats))
    for w in ["me", "he", "it", "us", "who", "am", "cap", "pin", "salt",
              "aid", "happy", "abandon", "aachoo"]:
        if w in merged:
            print("  sample", w, merged[w][0], str(merged[w][1])[:140])


if __name__ == "__main__":
    main()
