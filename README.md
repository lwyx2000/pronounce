# pronounce-svc — 单词发音共用模块

一个可复用的「英文单词 → 音标 + 真人发音音频 + 中文释义」模块。既可以作为
**Python 库**被其他项目 import，也可以作为**独立 FastAPI 服务**运行。

## 特性

- **离线词库**：内置 25 份 Qwerty Learner 主流英语考试词库 —— 四六级/考研、托福/雅思/
  GRE/GMAT、4000/3000 词、**中考/高考、人教 PEP 小学/初中/高中、剑桥 KET/PET**
  + xgn_study 课程词库，合计 1.4 万+ 去重词条的中文释义与音标，
  **无需联网即可返回释义与音标**（KET/PET 无本地音标，发音走在线兜底）。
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
| GET | `/api/pronounce?word=hello&accent=uk` | 音标 + 音频URL + 中文释义（accent: auto/uk/us）|
| GET | `/api/words?q=wat&limit=30` | 本地词库模糊搜索（前端联想） |
| GET | `/api/dicts` | 已加载词库清单 + 去重释义总词数 |
| GET | `/audio/{file}.mp3` | 已缓存的音频文件 |
| GET | `/api/health` | 健康检查 + 统计 |
| GET | `/api/asr/status` | 跟读评分模型是否可用 |
| POST | `/api/asr/transcribe` | 语音识别 + 跟读评分（audio=base64 PCM16 16k 单声道, sample_rate, target）|
| GET | `/` | 内置说明网页（功能介绍 / 接口说明 / 在线试用）|

### 英英释义（`en_definition`）

`/api/pronounce` 在中文释义 `translation` 之外额外返回 `en_definition`（英文释义，无对应词条时为 `null`）。
数据离线预生成写入 MySQL `word.en_definition` 并由 Redis 加载，按以下优先级取词：

1. `eneko98/Oxford-Corpus`（`word`/`pos`/`definitions`，22,879 条）
2. `DevangMstryls/Oxford-English-Dictionary-41K-words`（`oedict.sql`，41,131 编号）
3. `cduica/Oxford-Dictionary-Json`（`dicts.json`，58,766 条）
4. Wiktionary（`mhollingshead/open-dictionary`，26 万+ 词）

生成脚本：`scripts/build_en_definitions.py`（输入四份原始数据 + 线上词表，输出 `word<TAB>source<TAB>en_definition`）。

### 例句文本

`/api/pronounce` 同时按 `word.ex_audio_id` / `ex2_audio_id` 带出对应例句的中英文本
（`example_en` / `example_zh`、`example2_en` / `example2_zh`，无例句时为 `null`），
与 `example_audio_url` / `example2_audio_url` 一一对应；启动时建立 `audio_id → example` 内存映射，无额外查询开销。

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

## 4. 部署（Codeup + Jenkins → 53 :8099）

代码托管在 `git@codeup.aliyun.com:601d027657a5c7b95a42cb0c/english_api.git`，
由 Jenkins 作业 **english-api-deploy**（Jenkins UI: `http://192.168.3.53:8082`，
53 上 Jenkins 容器映射宿主 `:8082`）自动拉取并部署到 53。

```bash
# 本地改完代码后提交并推送到 Codeup（本机无 Codeup SSH 权限，走 53 中继）
git add -A && git commit -m "..." && git bundle create english_api.bundle master
scp english_api.bundle sos@192.168.3.53:/tmp/
# 在 53 上：git clone english_api.git 后 git fetch bundle 再 push origin --all

# 触发部署：Jenkins 作业 english-api-deploy（参数 GIT_BRANCH，默认 master）
# 该作业 SSH 到 sos@192.168.3.53 执行 /home/sos/deploy_english_api.sh：
#   git clone english_api.git -> /home/sos/apps/english_api
#   docker compose -p pronounce-svc down   （复用端口 8099 + 音频卷 pronounce-svc_pronounce_data）
#   COMPOSE_PROJECT_NAME=pronounce-svc docker compose up -d --build
```

`pronounce-svc_pronounce_data` 命名卷持久化音频缓存，重建容器不丢。

> 手动部署（应急）：在 53 上直接 `bash /home/sos/deploy_english_api.sh` 即可，无需 Jenkins。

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
