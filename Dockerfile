# syntax=docker/dockerfile:1
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# 先建用户，最后再切；构建阶段仍以 root 安装依赖
RUN adduser --disabled-password --gecos "" --uid 10001 appuser

COPY pyproject.toml README.md ./
COPY app ./app
RUN pip install --upgrade pip && pip install .

RUN mkdir -p /app/data && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

# 探针用标准库，不额外装 curl
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD python -c "import json,sys,urllib.request; \
d=json.load(urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)); \
sys.exit(0 if d.get('status')=='ok' else 1)"

# 必须单 worker：后台任务注册表在进程内（见 README「已知限制」）
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
