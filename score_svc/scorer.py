"""OpenPronounce 封装：单句发音评分（音素级）。

设计约束（实测得出）：
  * 读指定文本模式下 OpenPronounce 不切段，整段波形一次前向；75s 音频要 70s 才出分，
    且评分模型只在 2~12 词的句子上训练过。所以**这里只处理单句**（≤12s / ≤12 词），
    长课文由前端按句调用本接口。
  * transcription=False / acoustic=False 时只加载音素模型（wav2vec2-lv-60-espeak-cv-ft），
    不需要 wav2vec2-large-960h，省 1.2GB 磁盘与一半内存，单句 1.7~2.0s。
  * 全局锁串行：模型常驻约 1.8GB，多请求并发会叠内存，排队比 OOM 好。
"""
import base64
import logging
import os
import threading
import time

import numpy as np

SAMPLE_RATE = 16000
# 单句上限：超过就拒绝，避免一条请求把锁占死（前端按词数估时，不会录这么久）
MAX_SECONDS = 20.0
LOCK_TIMEOUT = 45.0
# 慢日志阈值：正常单句 1.7~2.0s，超过 3s 就记一条，方便 docker logs 排查
SLOW_TOTAL = 3.0
SLOW_LOCK_WAIT = 0.5

logger = logging.getLogger("score")

_lock = threading.Lock()
_ready = False
_error = ""

_ISSUE_ZH = {
    "too_short": "录音太短了",
    "silent": "没录到声音",
    "too_quiet": "声音太小，靠近麦克风再读一次",
    "clipped": "声音太大爆音了，离麦克风远一点",
    "noisy": "环境有点吵，换个安静的地方",
}


def _speech():
    from openpronounce import speech  # 延迟导入：没装依赖时服务仍能起

    return speech


def warmup():
    """启动时把音素模型加载起来（失败不影响进程，只让状态接口报不可用）。"""
    global _ready, _error
    try:
        from openpronounce import phones

        phones.recognize_phones(np.zeros(SAMPLE_RATE, dtype=np.float32), SAMPLE_RATE, lang="en")
        _ready = True
        _error = ""
    except Exception as e:  # noqa: BLE001
        _ready = False
        _error = f"{type(e).__name__}: {e}"
    return _ready


def available():
    return {"available": _ready, "error": _error}


def decode_pcm16(b64):
    """base64 的 16kHz 单声道 PCM16 → float32 波形。"""
    raw = base64.b64decode(b64, validate=False)
    if len(raw) < 2 or len(raw) % 2:
        raise ValueError("音频数据不完整")
    pcm = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    return pcm


def trim_silence(wav, sr=SAMPLE_RATE, frame=0.02, top_db=38.0, pad=0.12):
    """裁掉首尾静音（孩子按下按钮到开口、说完到松手都有空白），
    少算一点是一点；保留 pad 秒余量防止吞掉首尾音。"""
    if len(wav) < int(sr * 0.3):
        return wav
    n = int(sr * frame)
    frames = len(wav) // n
    if frames < 3:
        return wav
    rms = np.sqrt(np.mean(wav[: frames * n].reshape(frames, n) ** 2, axis=1) + 1e-12)
    peak = float(rms.max())
    if peak <= 1e-5:
        return wav
    loud = np.where(20 * np.log10(rms / peak) > -top_db)[0]
    if len(loud) == 0:
        return wav
    start = max(0, int(loud[0] * n - pad * sr))
    end = min(len(wav), int((loud[-1] + 1) * n + pad * sr))
    return wav[start:end]


def _word_status(report, threshold=0.35):
    if report.get("missing"):
        return "missing"
    if report.get("mispronounced"):
        return "bad"
    conf = float(report.get("confidence") or 0)
    return "warn" if conf >= threshold * 0.6 else "ok"


def _shape(res, duration):
    diff = res.get("differences") or {}
    scores = res.get("scores") or {}
    words = []
    for r in diff.get("words", []):
        conf = float(r.get("confidence") or 0)
        status = _word_status(r)
        item = {
            "word": r.get("word", ""),
            "status": status,
            "score": int(round(100 * (1 - min(1.0, max(0.0, conf))))),
            "start": r.get("start"),
            "end": r.get("end"),
        }
        if status in ("bad", "warn"):
            item["expected"] = "".join(r.get("expected") or [])
            item["heard"] = "".join(r.get("actual") or [])
        words.append(item)

    quality = res.get("audio_quality") or {}
    issues = [_ISSUE_ZH.get(i, i) for i in quality.get("issues", [])]
    reliable = bool(res.get("reliable", True))
    reasons = res.get("reasons") or []
    verdict = _verdict(reliable, reasons, words)

    hit = sum(1 for w in words if w["status"] in ("ok", "warn"))
    total = len(words)
    return {
        "score": res.get("score"),
        "scores": {
            "total": scores.get("total"),
            "accuracy": scores.get("accuracy"),
            "fluency": scores.get("fluency"),
            "prosodic": scores.get("prosodic"),
        },
        "reliable": reliable,
        "verdict": verdict,
        "issues": issues,
        "reasons": reasons,
        "words": words,
        "hit": hit,
        "total": total,
        "heard": " ".join(diff.get("heard_phones") or []),
        "duration": round(duration, 2),
        "tip": _tip(words, scores, verdict),
    }


def _verdict(reliable, reasons, words):
    """把库给的英文原因归成几类，前端按类决定怎么提示、算不算一次失败。

    ok      正常评分
    missing 漏读（少数词没读）
    extra   多读了句子以外的内容
    mismatch 读的根本不是这一句
    unclear 其它不可靠情况（太吵/太小声等）
    """
    if reliable:
        return "ok"
    text = " | ".join(reasons).lower()
    if "not in the sentence" in text:
        return "extra"
    # 整句大半的词都对不上：库会报成「漏读」，但对孩子来说其实是读成了另一句，
    # 这时给「漏读某个词」的建议是误导，要说清楚是句子不对。
    bad = sum(1 for w in words if w["status"] == "bad")
    if bad and bad * 2 >= max(1, len(words)):
        return "mismatch"
    if "does not match the sentence" in text:
        return "mismatch"
    if "not said" in text:
        return "missing"
    return "unclear"


def _tip(words, scores, verdict):
    """一句话建议：优先说最该改的那一个词，而不是罗列所有问题。"""
    missing = [w["word"] for w in words if w["status"] == "missing"]
    bad = [w for w in words if w["status"] == "bad"]
    if verdict == "extra":
        return "多读了一些内容，按屏幕上的这一句读"
    if verdict == "mismatch":
        return "读的好像不是这一句，先听一遍示范再读"
    if verdict == "unclear":
        return "没太听清这一句，离麦克风近一点再读一次"
    if bad:
        w = bad[0]
        heard = w.get("heard") or ""
        expected = w.get("expected") or ""
        if heard and expected:
            return f"{w['word']} 读得不太准：应该是 /{expected}/，听起来像 /{heard}/"
        return f"{w['word']} 再读清楚一点"
    if missing:
        return "漏读了 " + "、".join(missing[:3])
    fluency = scores.get("fluency")
    if isinstance(fluency, (int, float)) and fluency < 70:
        return "节奏再稳一点，一口气读完"
    accuracy = scores.get("accuracy")
    if isinstance(accuracy, (int, float)) and accuracy < 75:
        return "有几个音再咬清楚一点"
    return "读得很标准"


def score_sentence(b64_audio, text):
    """base64 PCM16 + 句子文本 → 评分结果。串行执行，排队超时报错。"""
    t0 = time.perf_counter()
    if not _ready:
        raise RuntimeError(_error or "评分模型还没准备好")
    text = (text or "").strip()
    if not text:
        raise ValueError("缺少要跟读的文本")
    if len(text) > 400:
        raise ValueError("文本太长，请按句跟读")
    wav = decode_pcm16(b64_audio)
    duration = len(wav) / SAMPLE_RATE
    if duration > MAX_SECONDS:
        raise ValueError(f"录音太长（{duration:.0f}s），请一次读一句")
    if duration < 0.3:
        raise ValueError("录音太短了")
    wav = trim_silence(wav)
    t_prep = time.perf_counter()

    t_wait = time.perf_counter()
    if not _lock.acquire(timeout=LOCK_TIMEOUT):
        logger.warning(
            "SLOW score lock timeout wait=%.3fs audio=%.2fs words=%d text=%r",
            time.perf_counter() - t_wait, duration, len(text.split()), text,
        )
        raise RuntimeError("排队太久，请稍后再试")
    wait = time.perf_counter() - t_wait
    try:
        t_infer = time.perf_counter()
        res = _speech().compare_audio_with_text(
            wav, text, lang="en", acoustic=False, prosody=False, transcription=False
        )
        infer = time.perf_counter() - t_infer
    finally:
        _lock.release()

    total = time.perf_counter() - t0
    if total >= SLOW_TOTAL or wait >= SLOW_LOCK_WAIT:
        logger.warning(
            "SLOW score total=%.3fs prep=%.3fs wait=%.3fs infer=%.3fs audio=%.2fs words=%d text=%r",
            total, t_prep - t0, wait, infer, duration, len(text.split()), text,
        )
    else:
        logger.info(
            "score total=%.3fs prep=%.3fs wait=%.3fs infer=%.3fs audio=%.2fs words=%d",
            total, t_prep - t0, wait, infer, duration, len(text.split()),
        )
    return _shape(res, len(wav) / SAMPLE_RATE)
