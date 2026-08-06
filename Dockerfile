FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/ || pip install --no-cache-dir -r requirements.txt
COPY . .
# 以包形式安装（含 dicts/*.json 包数据）；控制台脚本 pronounce-svc 也可用
RUN pip install --no-cache-dir . -i https://mirrors.aliyun.com/pypi/simple/ || pip install --no-cache-dir .
EXPOSE 8000
CMD ["sh", "-c", "uvicorn pronounce_svc.server:app --host 0.0.0.0 --port 8000"]
