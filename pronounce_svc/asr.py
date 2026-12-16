"""英文语音识别（跟读评分用）。

- 引擎：sherpa-onnx 的 NeMo CTC Conformer small（int8，CPU 可跑，约 46MB）。
- 模型放 DATA_DIR/asr/sherpa-onnx-nemo-ctc-en-conformer-small/，
  由 scripts/fetch-asr-model.sh 从 hf-mirror 下载（GitHub 直连不通）。
- 单例识别器 + 线程锁串行化：sherpa 的 OfflineRecognizer 不是并发安全的，
  多请求同时 decode 会出错，必须加锁排队。
- 词级对齐：把标准文本与识别文本做词级编辑距离回溯，标出每个词的命中/读错/漏读，
  并给出整体相似度总分（0-100）。
"""
import os
import re
import threading

DATA_DIR = os.environ.get("DATA_DIR", "/data")
ASR_MODEL_DIR = os.path.join(
    DATA_DIR, "asr", "sherpa-onnx-nemo-ctc-en-conformer-small"
)

_lock = threading.Lock()  # 串行化 decode
_recognizer = None
_init_failed = False
_init_error = ""


def model_ready() -> bool:
    """模型文件是否齐全（不加载模块，只查文件）。"""
    return (
        os.path.isfile(os.path.join(ASR_MODEL_DIR, "model.int8.onnx"))
        and os.path.isfile(os.path.join(ASR_MODEL_DIR, "tokens.txt"))
    )


def asr_available() -> dict:
    """健康检查：模块可导入 + 模型齐全。"""
    result = {"available": False, "model_ready": model_ready(), "error": ""}
    try:
        import sherpa_onnx  # noqa: F401
    except Exception as e:  # noqa: BLE001
        result["error"] = f"sherpa_onnx 未安装: {e}"
        return result
    if not result["model_ready"]:
        result["error"] = "ASR 模型未下载"
        return result
    result["available"] = True
    return result


def _get_recognizer():
    """懒加载单例识别器。"""
    global _recognizer, _init_failed, _init_error
    if _recognizer is not None:
        return _recognizer
    if _init_failed:
        raise RuntimeError(_init_error or "ASR 识别器初始化失败")
    if not model_ready():
        raise RuntimeError("ASR 模型未下载")
    try:
        import sherpa_onnx
    except Exception as e:  # noqa: BLE001
        _init_failed = True
        _init_error = f"sherpa_onnx 未安装: {e}"
        raise RuntimeError(_init_error)
    try:
        _recognizer = sherpa_onnx.OfflineRecognizer.from_nemo_ctc(
            model=os.path.join(ASR_MODEL_DIR, "model.int8.onnx"),
            tokens=os.path.join(ASR_MODEL_DIR, "tokens.txt"),
            num_threads=2,
            sample_rate=16000,
            feature_dim=80,
            debug=0,
        )
        return _recognizer
    except Exception as e:  # noqa: BLE001
        _init_failed = True
        _init_error = f"ASR 识别器初始化失败: {e}"
        raise RuntimeError(_init_error)


def warmup():
    """启动时预热模型，避免首次请求冷启动卡几秒。失败不影响服务启动。"""
    try:
        _get_recognizer()
        return True
    except Exception as e:  # noqa: BLE001
        print(f"[asr] 预热失败（不影响启动）: {e}")
        return False


def pcm16_base64_to_float32(audio_b64: str) -> "list[float]":
    """base64 编码的 PCM16 (little-endian, 16kHz 单声道) -> float32 采样列表。"""
    import base64

    raw = base64.b64decode(audio_b64)
    if len(raw) < 2 or len(raw) % 2 != 0:
        raise ValueError("音频数据不是合法的 PCM16")
    n = len(raw) // 2
    return [int.from_bytes(raw[i * 2 : i * 2 + 2], "little", signed=True) / 32768 for i in range(n)]


_WORD_RE = re.compile(r"[a-z0-9']+")


def _tokenize(text: str) -> list:
    return _WORD_RE.findall((text or "").lower())


def _word_align(target: str, heard: str) -> tuple:
    """词级编辑距离回溯，返回 (words, score)。

    words: [{word, status}]，status ∈ matched | wrong | missing
    score: 整体相似度 0-100 = round(1 - distance / max(len(target), len(heard)) * 100)
    """
    a = _tokenize(target)  # 标准
    b = _tokenize(heard)  # 识别
    n, m = len(a), len(b)
    if n == 0:
        return [], 0
    # dp[i][j] = a[:i] 与 b[:j] 的最小编辑距离
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        dp[i][0] = i
    for j in range(m + 1):
        dp[0][j] = j
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            dp[i][j] = min(dp[i - 1][j] + 1, dp[i][j - 1] + 1, dp[i - 1][j - 1] + cost)
    # 回溯：给每个目标词标状态
    words = [{"word": a[i - 1], "status": "wrong"} for i in range(1, n + 1)]
    i, j = n, m
    while i > 0 and j > 0:
        if a[i - 1] == b[j - 1] and dp[i][j] == dp[i - 1][j - 1]:
            words[i - 1]["status"] = "matched"
            i -= 1
            j -= 1
        elif dp[i][j] == dp[i - 1][j - 1] + 1:
            i -= 1  # wrong: a[i-1] 被替换
            j -= 1
        elif dp[i][j] == dp[i - 1][j] + 1:
            words[i - 1]["status"] = "missing"  # a[i-1] 没读到
            i -= 1
        else:
            j -= 1  # extra: 识别里多出的词，跳过
    while i > 0:
        words[i - 1]["status"] = "missing"
        i -= 1
    score = round(max(0, 1 - dp[n][m] / max(n, m)) * 100)
    return words, score


def transcribe(audio_b64: str, sample_rate: int, target: str = "") -> dict:
    """识别一段 PCM16 音频并（若给了 target）做跟读评分。"""
    if sample_rate != 16000:
        raise ValueError("sample_rate 必须为 16000")
    samples = pcm16_base64_to_float32(audio_b64)
    if not samples:
        raise ValueError("音频为空")
    # 串行 decode：锁覆盖 create_stream + decode，避免并发冲突
    with _lock:
        recognizer = _get_recognizer()
        stream = recognizer.create_stream()
        stream.accept_waveform(sample_rate, samples)
        recognizer.decode_stream(stream)
        text = (stream.result.text or "").strip()
    result = {"text": text}
    if target:
        words, score = _word_align(target, text)
        passed = score >= 70
        result.update(
            {
                "score": score,
                "words": words,
                "passed": passed,
                "hit": sum(1 for w in words if w["status"] == "matched"),
                "total": len(words),
            }
        )
    return result
