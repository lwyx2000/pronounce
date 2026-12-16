FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/ || pip install --no-cache-dir -r requirements.txt
COPY . .
# 以包形式安装（含 dicts/*.json 包数据）；控制台脚本 pronounce-svc 也可用
RUN pip install --no-cache-dir . -i https://mirrors.aliyun.com/pypi/simple/ || pip install --no-cache-dir .
EXPOSE 8000
# 启动时确保 ASR 模型就位（volume 持久化，已下载则秒过），再起服务
CMD ["sh", "-c", "python -m pronounce_svc.fetch_asr_model && uvicorn pronounce_svc.server:app --host 0.0.0.0 --port 8000"]
