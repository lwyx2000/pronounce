"""启动前把音素模型拉到 HF_HOME（走 hf-mirror，直连 huggingface.co 不通）。

只下评分真正用得到的文件：配置 + 词表 + 一份权重。
transcription=False 时不需要 wav2vec2-large-960h，所以这里不拉它。
"""
import os
import sys

REPO = "facebook/wav2vec2-lv-60-espeak-cv-ft"
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")


def fetch():
    from huggingface_hub import HfApi, snapshot_download

    api = HfApi()
    files = api.list_repo_files(REPO)
    wanted = [f for f in files if f.endswith((".json", ".txt"))]
    weight = "model.safetensors" if "model.safetensors" in files else "pytorch_model.bin"
    wanted.append(weight)
    print(f"[score] 准备 {REPO}: {wanted}", flush=True)
    snapshot_download(REPO, allow_patterns=wanted)
    print("[score] 模型就绪", flush=True)


if __name__ == "__main__":
    try:
        fetch()
    except Exception as e:  # noqa: BLE001
        print(f"[score] 模型下载失败：{e}", flush=True)
        sys.exit(1)
