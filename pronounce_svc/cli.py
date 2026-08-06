"""命令行入口（pip install 后可用 ``pronounce-svc`` 命令）。

子命令：
  serve            启动 FastAPI 服务（默认 0.0.0.0:8000）
  seed             批量预拉取发音音频
  download-dicts  下载 Qwerty Learner 词库
"""
import argparse
import sys


def main(argv=None):
    ap = argparse.ArgumentParser(prog="pronounce-svc", description="单词发音共用模块")
    sub = ap.add_subparsers(dest="cmd")

    s = sub.add_parser("serve", help="启动发音接口服务")
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--port", type=int, default=8000)

    sd = sub.add_parser("seed", help="批量预拉取音频")
    sd.add_argument("--source", default="dicts")
    sd.add_argument("--xgn", default=None)
    sd.add_argument("--qwerty", default=None)
    sd.add_argument("--words", default=None)
    sd.add_argument("--accent", default="uk")
    sd.add_argument("--delay", type=float, default=0.4)

    sub.add_parser("download-dicts", help="下载 Qwerty Learner 词库")

    args = ap.parse_args(argv)

    if args.cmd == "seed":
        from . import seed
        sys.argv = ["pronounce-svc-seed"]
        if args.source != "dicts":
            sys.argv += ["--source", args.source]
        if args.xgn:
            sys.argv += ["--xgn", args.xgn]
        if args.qwerty:
            sys.argv += ["--qwerty", args.qwerty]
        if args.words:
            sys.argv += ["--words", args.words]
        sys.argv += ["--accent", args.accent, "--delay", str(args.delay)]
        seed.main()
    elif args.cmd == "download-dicts":
        from . import download_dicts
        download_dicts.main()
    else:
        import uvicorn
        uvicorn.run("pronounce_svc.server:app", host=args.host, port=args.port)


if __name__ == "__main__":
    main()
