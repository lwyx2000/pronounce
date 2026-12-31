#!/usr/bin/env python3
"""Build English-to-English definitions for pronounce-svc word list.

Priority (user specified):
  1. eneko98/Oxford-Corpus            (oxford_corpus.json: word, pos, definitions)
  2. DevangMstryls/Oxford-English-Dictionary-41K-words (oedict.sql: word, meaning)
  3. cduica/Oxford-Dictionary-Json    (dicts.json: word, definition)
  4. Wiktionary (mhollingshead/open-dictionary: api/<a-z>/<prefix>.json)

Usage:
  python3 build_en_definitions.py --data DIR --words words.txt --out en_definitions.tsv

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
    return {w: truncate(" / ".join(v[:2])) for w, v in out.items()}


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
    return {w: truncate(out[w][0]) for w in out}


def load_dicts_json(path):
    data = json.load(open(path, encoding="utf-8"))
    out = {}
    for row in data:
        w = (row.get("word") or "").strip().lower()
        d = clean(row.get("definition") or "")
        if w and d and not XREF_RE.match(d) and w not in out:
            out[w] = truncate(d)
    return out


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
                out[w] = truncate(" / ".join(chunks))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--words", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    import os
    d = args.data
    ours = [x.strip().lower() for x in open(args.words, encoding="utf-8") if x.strip()]
    sources = [
        ("oxford_corpus", os.path.join(d, "oxford_corpus.json"), load_oxford_corpus),
        ("oedict", os.path.join(d, "oedict.sql"), load_oedict_sql),
        ("dicts_json", os.path.join(d, "dicts.json"), load_dicts_json),
        ("wiktionary", os.path.join(d, "open-dictionary.zip"), load_wiktionary),
    ]
    merged = {}
    stats = {}
    for name, path, fn in sources:
        mapping = fn(path)
        added = 0
        for w in ours:
            if w not in merged and mapping.get(w):
                merged[w] = (name, mapping[w])
                added += 1
        stats[name] = added
        print(f"{name}: dict={len(mapping)} newly_filled={added} total={len(merged)}", flush=True)

    with open(args.out, "w", encoding="utf-8", newline="\n") as f:
        for w in ours:
            if w in merged:
                src, text = merged[w]
                f.write(f"{w}\t{src}\t{text}\n")
    print("written:", len(merged), "/", len(ours), "missing:", len(ours) - len(merged))
    print("by source:", stats)
    for w in ["abandon", "happy", "book", "run", "above", "about", "abide", "aachoo"]:
        if w in merged:
            print("  sample", w, merged[w])


if __name__ == "__main__":
    main()
