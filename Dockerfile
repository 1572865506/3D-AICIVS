# 3D-AICIVS 商业化生产镜像（Python 3.11 + 非 root 用户 + 内置健康检查）
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    AICIVS_HOST=0.0.0.0 \
    AICIVS_SAAS_DB=/app/data/saas.db \
    AICIVS_PROGRESSIVE_EXPERIMENT=1

WORKDIR /app

# 安装最小运行时依赖（Excel 导入导出与图像处理）
RUN pip install --no-cache-dir openpyxl Pillow

# 复制应用代码与前端静态资源（排除本地敏感数据由运行期挂载提供）
COPY backend/ ./backend/
COPY config/ ./config/
COPY frontend/ ./frontend/
COPY index.html ./index.html

# 创建数据持久化目录与非 root 运行用户
RUN mkdir -p /app/data \
    && groupadd --system aicivs \
    && useradd --system --gid aicivs --create-home --home-dir /home/aicivs aicivs \
    && chown -R aicivs:aicivs /app

USER aicivs

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import sys, urllib.request; r = urllib.request.urlopen('http://127.0.0.1:8080/api/v1/health', timeout=3); sys.exit(0 if r.status == 200 else 1)"

CMD ["python", "backend/server.py", "8080", "0.0.0.0"]
