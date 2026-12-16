"""下载英文 ASR 模型到 DATA_DIR/asr（走 hf-mirror，GitHub 直连不通）。

容器启动时调用；已存在且非空的文件跳过（volume 持久化，重建镜像不重下）。
用 requests（项目已有依赖）：hf-mirror 的 resolve 会 302 到 CDN，
urllib 默认 UA 跟 302 会被 CDN 403，requests 带浏览器 UA 可正常跟随。
"""
import os
import time

import requests

BASE = "https://hf-mirror.com/csukuangfj/sherpa-onnx-nemo-ctc-en-conformer-small/resolve/main"
FILES = ("model.int8.onnx", "tokens.txt")
HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}


def fetch():
    data_dir = os.environ.get("DATA_DIR", "/data")
    target_dir = os.path.join(data_dir, "asr", "sherpa-onnx-nemo-ctc-en-conformer-small")
    os.makedirs(target_dir, exist_ok=True)
    for name in FILES:
        target = os.path.join(target_dir, name)
        if os.path.isfile(target) and os.path.getsize(target) > 0:
            print(f"[asr] {name} 已存在，跳过", flush=True)
            continue
        url = f"{BASE}/{name}"
        print(f"[asr] 下载 {name} ...", flush=True)
        tmp = target + ".part"
        last_err = None
        for attempt in range(3):
            try:
                with requests.get(url, headers=HEADERS, stream=True, timeout=60) as r:
                    r.raise_for_status()
                    with open(tmp, "wb") as f:
                        for chunk in r.iter_content(chunk_size=1 << 20):
                            if chunk:
                                f.write(chunk)
                if os.path.getsize(tmp) == 0:
                    raise RuntimeError("下载到空文件")
                os.replace(tmp, target)
                last_err = None
                break
            except Exception as e:  # noqa: BLE001
                last_err = e
                print(f"[asr] {name} 第 {attempt + 1} 次失败: {e}", flush=True)
                time.sleep(2 * (attempt + 1))
        if last_err is not None:
            raise RuntimeError(f"下载 {name} 失败: {last_err}")
        print(f"[asr] {name} 完成 ({os.path.getsize(target)} bytes)", flush=True)


if __name__ == "__main__":
    fetch()
