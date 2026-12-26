"""单句发音评分服务（FastAPI）。

路由：
  GET  /api/health         健康检查
  GET  /api/score/status   评分模型是否可用
  POST /api/score          一句话的发音评分（base64 PCM16 + 文本）

与 pronounce-svc（单词发音 / sherpa ASR）分开部署：这边依赖 torch，
镜像大、内存常驻 1.8GB，混在一起会让单词发音服务跟着一起变慢或崩。
"""
import os

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from . import scorer

app = FastAPI(title="Sentence Pronunciation Score API", version="1.0.0")

# App 里是跨域 fetch（origin http://localhost），nginx 那边也会补 CORS 头，这里兜底
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type"],
)


@app.on_event("startup")
def _startup():
    scorer.warmup()


@app.get("/api/health")
def health():
    return {"status": "ok", **scorer.available()}


@app.get("/api/score/status")
def score_status():
    return scorer.available()


class ScoreRequest(BaseModel):
    audio: str  # base64 编码的 PCM16（16kHz 单声道 little-endian）
    sample_rate: int = 16000
    text: str  # 这一句的英文原文


@app.post("/api/score")
def score(req: ScoreRequest):
    if not req.audio:
        raise HTTPException(status_code=400, detail="缺少录音")
    if req.sample_rate != 16000:
        raise HTTPException(status_code=400, detail="sample_rate 必须是 16000")
    try:
        return scorer.score_sentence(req.audio, req.text)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"评分失败: {type(e).__name__}: {e}")
