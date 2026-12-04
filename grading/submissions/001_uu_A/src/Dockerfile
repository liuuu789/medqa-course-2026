FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN apt-get update && apt-get install -y --no-install-recommends git openssh-client \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
# 先装 CPU 版 torch，避免默认拉取 CUDA 依赖（镜像体积从 3GB+ 降到 ~1GB）
RUN pip install torch==2.5.1 --index-url https://download.pytorch.org/whl/cpu \
    && pip install -r requirements.txt

COPY . .
EXPOSE 8000
CMD ["uvicorn", "GUI:app", "--host", "0.0.0.0", "--port", "8000"]
