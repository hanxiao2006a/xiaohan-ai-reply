# 晓寒AI回复系统 Railway 部署镜像（纯标准库，requirements 为可选增强）
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt || true
COPY app.py kb.py ocr.py providers.py dict_engine.py mcp_client.py mcp_server.py mcp_tools.py admin.html ./
COPY connectors ./connectors
COPY dict ./dict
COPY docs ./docs
ENV HOST=0.0.0.0
# PORT 由 Railway 注入；DATA_DIR 指向挂载的 Volume（见操作单）
ENV DATA_DIR=/data
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python3 -c "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('PORT','8765')+'/api/health',timeout=4)" || exit 1
CMD ["python3", "app.py"]
