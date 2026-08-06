"""下载 Qwerty Learner 词库 JSON 到本包的 dicts/ 目录。

Qwerty Learner 仓库 public/dicts/ 下有数百个词典（CET4/6、GRE、TOEFL、IELTS、
考研、GMAT、4000/3000 词等），本脚本下载一份精选主流英语考试词库作为共用模块的
默认词库数据。镜像按可达性自动回退。

用法：
  python -m pronounce_svc.download_dicts            # 下载 CORE_DICTS
  python -m pronounce_svc.download_dicts --all      # 下载仓库全部词典（很大）
  python -m pronounce_svc.download_dicts --files CET4_T.json CET6_T.json
"""
import argparse
import os
import sys

import requests

REPO = "RealKai42/qwerty-learner"
BRANCH = "master"
DICTS_PATH = "public/dicts"

MIRRORS = [
    f"https://raw.githubusercontent.com/{REPO}/{BRANCH}/{DICTS_PATH}",
    f"https://cdn.jsdelivr.net/gh/{REPO}@{BRANCH}/{DICTS_PATH}",
    f"https://raw.gitmirror.com/{REPO}/{BRANCH}/{DICTS_PATH}",
    f"https://github.moeyy.xyz/https://raw.githubusercontent.com/{REPO}/{BRANCH}/{DICTS_PATH}",
]

# 精选主流英语考试词库（覆盖最通用的英文单词中文释义 + 音标）
CORE_DICTS = [
    "CET4_T.json",
    "CET6_T.json",
    "GRE3000_3_T.json",
    "GRE-computer-based-test.json",
    "Categorized_TOEFL_Vocabulary_by_Zhanghongyan.json",
    "KaoYan_2024.json",
    "IELTSVocabularyBible.json",
    "GMAT_3_T.json",
    "4000_Essential_English_Words-meaning.json",
    "3000_ClassRoom_English_Words.json",
    "Merriam_Webster_sVocabularyBuilder.json",
]

DICTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dicts")
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}


def _reachable_mirror():
    for base in MIRRORS:
        try:
            r = requests.get(base + "/CET4_T.json", headers=HEADERS, timeout=12)
            if r.status_code == 200 and len(r.content) > 1000:
                return base
        except Exception:
            continue
    return None


def download(files, mirror):
    os.makedirs(DICTS_DIR, exist_ok=True)
    ok = 0
    for f in files:
        url = f"{mirror}/{f}"
        try:
            r = requests.get(url, headers=HEADERS, timeout=90)
            if r.status_code == 200 and len(r.content) > 100:
                out = os.path.join(DICTS_DIR, f)
                with open(out, "wb") as fh:
                    fh.write(r.content)
                print(f"  ✓ {f}  ({len(r.content)//1024} KB)")
                ok += 1
            else:
                print(f"  ✗ {f}  HTTP {r.status_code}")
        except Exception as e:  # noqa
            print(f"  ✗ {f}  {e}")
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true", help="下载仓库全部词典")
    ap.add_argument("--files", nargs="*", help="指定文件名列表")
    args = ap.parse_args()

    if args.all:
        mirror = _reachable_mirror()
        if not mirror:
            print("无可达镜像，无法列举全部词典。请手动下载。")
            sys.exit(1)
        # 列举全部词典文件名
        api = f"https://api.github.com/repos/{REPO}/git/trees/{BRANCH}?recursive=1"
        try:
            tree = requests.get(api, timeout=20).json()
            files = [t["path"].split("/")[-1] for t in tree.get("tree", [])
                     if t["path"].startswith(DICTS_PATH) and t["path"].endswith(".json")]
        except Exception as e:  # noqa
            print("列举失败:", e)
            sys.exit(1)
    else:
        files = args.files or CORE_DICTS
        mirror = _reachable_mirror()
        if not mirror:
            print("所有镜像均不可达。请在网络可达环境运行（如 53 服务器），"
                  "或手动把 Qwerty Learner 的 public/dicts/*.json 放入 dicts/。")
            sys.exit(1)

    print(f"使用镜像: {mirror}")
    print(f"下载 {len(files)} 个词典 -> {DICTS_DIR}")
    n = download(files, mirror)
    print(f"完成：成功 {n}/{len(files)}")


if __name__ == "__main__":
    main()
