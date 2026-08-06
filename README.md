# pronounce-svc — 单词发音共用模块

一个可复用的「英文单词 → 音标 + 真人发音音频 + 中文释义」模块。既可以作为
**Python 库**被其他项目 import，也可以作为**独立 FastAPI 服务**运行。

## 特性

- **离线词库**：内置 11 份 Qwerty Learner 主流英语考试词库（CET4/6、GRE、TOEFL、
  IELTS、考研、GMAT、4000/3000 词等）+ xgn_study 课程词库，合计约 3 万+ 英文单词的
  中文释义与音标，**无需联网即可返回释义与音标**。
- **音频**：音标优先 dictionaryapi.dev 原生录音；失败自动回退有道 TTS（keyless，稳定）。
- **缓存**：SQLite 缓存已拉取的音标/音频，断点续传，避免重复请求。
- **可扩展**：往 `pronounce_svc/dicts/` 丢一个 `{name, trans, ukphone?, usphone?}`
  格式的 JSON 即可扩充词库。

## 1. 作为共用模块（库）使用

```bash
cd pronounce-svc
pip install -e .          # 或 pip install .
```

```python
from pronounce_svc import get_pronunciation, translate, phonetic_of, available_dicts

# 查一个词（音标 + 音频URL + 中文释义；首次会联网拉音频并缓存）
info = get_pronunciation("hello", prefer="uk")
# info = {"word":"hello","phonetic":"/həˈləʊ/","audio_url":"/audio/hello.mp3",
#          "translation":"int. 喂；你好 / n. 打招呼","cached":False,"accent":"uk"}

translate("hello")        # -> "int. 喂；你好 / n. 打招呼"
phonetic_of("hello","us") # -> "/həˈloʊ/"
available_dicts()         # -> ["CET4_T.json", "xgn_study.json", ...]
```

## 2. 作为服务运行

```bash
pip install -e .
pronounce-svc serve --host 0.0.0.0 --port 8000
# 或： uvicorn pronounce_svc.server:app --port 8000
```

接口：

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/pronounce?word=hello&accent=uk` | 音标 + 音频URL + 中文释义 |
| GET | `/api/words?q=wat` | 本地词库模糊搜索（前端联想） |
| GET | `/api/dicts` | 已加载词库清单 |
| GET | `/audio/{file}.mp3` | 已缓存的音频文件 |
| GET | `/api/health` | 健康检查 + 统计 |
| GET | `/` | 内置 demo 网页 |

## 3. 扩充 / 更新词库

```bash
# 下载一份精选主流考试词库（镜像自动回退；若本机不通，可在 53 等可达环境运行）
python -m pronounce_svc.download_dicts

# 批量预拉取全部 bundled 词的发音音频（断点续传）
python -m pronounce_svc.seed --source dicts --accent uk
```

也可直接从
[RealKai42/qwerty-learner](https://github.com/RealKai42/qwerty-learner) 的
`public/dicts/` 下载任意 `*.json` 放进 `pronounce_svc/dicts/` 即可，重启服务生效。

## 4. 部署到 53 服务器（:8099）

```bash
# 本机打包并传到 53
cd pronounce-svc
tar czf /tmp/pronounce-svc.tar.gz --exclude=__pycache__ --exclude=*.pyc -C . .
scp /tmp/pronounce-svc.tar.gz sos@192.168.3.53:/home/sos/apps/

# 53 上
ssh sos@192.168.3.53
mkdir -p /home/sos/apps/pronounce-svc && cd /home/sos/apps/pronounce-svc
tar xzf /home/sos/apps/pronounce-svc.tar.gz
cd /home/sos/apps/pronounce-svc
docker compose up -d --build
# 验证
curl localhost:8099/api/health
```

`pronounce_data` 命名卷持久化音频缓存，重建容器不丢。

## 目录结构

```
pronounce-svc/
├── pyproject.toml            # 打包（pip install -e .）+ 控制台脚本
├── requirements.txt
├── Dockerfile / docker-compose.yml
├── README.md
└── pronounce_svc/           # 可导入包
    ├── __init__.py          # 公共 API
    ├── vocab.py             # 词库加载（释义 + 音标），共用数据层
    ├── core.py              # 拉取 / 缓存 / 发音主逻辑
    ├── server.py            # FastAPI 应用
    ├── seed.py              # 批量预拉取 CLI
    ├── download_dicts.py    # Qwerty 词库下载 CLI
    ├── cli.py               # pronounce-svc 命令入口
    └── dicts/               # 内置词库 JSON（自动加载）
        ├── CET4_T.json ...
        └── xgn_study.json   # 课程专属词库（覆盖同词释义）
```
