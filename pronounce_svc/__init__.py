"""pronounce_svc — 单词发音共用模块。

既可作为 Python 库被其他项目 import，也可作为独立服务运行。

库用法示例：
    from pronounce_svc import get_pronunciation, translate, phonetic_of
    info = get_pronunciation("hello")          # 含音标/音频URL/中文释义
    print(translate("hello"))                  # 你好；向…打招呼
    print(phonetic_of("hello", "uk"))          # /həˈləʊ/

服务用法：
    pronounce-svc serve --port 8000
    # 或 uvicorn pronounce_svc.server:app
"""
from .vocab import (
    TRANSLATIONS,
    PHONETICS,
    available_dicts,
    phonetic_of,
    translate,
    size as vocab_size,
)
from .core import (
    AUDIO_DIR,
    DATA_DIR,
    cached_audio_count,
    get_pronunciation,
    lookup_cache,
    save_cache,
)

__all__ = [
    "TRANSLATIONS",
    "PHONETICS",
    "available_dicts",
    "phonetic_of",
    "translate",
    "vocab_size",
    "AUDIO_DIR",
    "DATA_DIR",
    "cached_audio_count",
    "get_pronunciation",
    "lookup_cache",
    "save_cache",
    "__version__",
]

__version__ = "0.1.0"
