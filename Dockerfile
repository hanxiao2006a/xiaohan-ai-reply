# 晓寒AI回复系统 · Docker 镜像（Render / Hugging Face Spaces / 自建 Docker 通用）
FROM python:3.12-slim

# PORT 可调：Render 会自动注入 PORT；HF Spaces 用 app_port=8765；本地默认 8765
ENV PYTHONUNBUFFERED=1 \
    PORT=8765 \
    HOST=0.0.0.0 \
    DATA_DIR=/app/data

# OCR 依赖：Tesseract 中文简体 + PDF 渲染（poppler）
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      tesseract-ocr tesseract-ocr-chi-sim poppler-utils \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# 先装依赖（利用缓存层）
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 拷贝项目（.dockerignore 已排除 data/、__pycache__ 等）
COPY . .

# 非 root 运行（HF Spaces 要求 uid 1000）；数据目录可写
RUN useradd -m -u 1000 appuser \
 && mkdir -p /app/data \
 && chown -R appuser:appuser /app
USER appuser

EXPOSE 8765

# 数据持久化：自建 Docker 用 -v 卷挂载 /app/data；Render 付费盘挂载到 /app/data
VOLUME ["/app/data"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python3 -c "import urllib.request,os; urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('PORT','8765')+'/api/health', timeout=4)" || exit 1

CMD ["python3", "app.py"]
