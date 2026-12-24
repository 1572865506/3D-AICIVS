# 3D-AICIVS 商业化生产镜像（多阶段构建：Rust 加速核 + Python 3.11 + 非 root 用户 + 内置健康检查）

# --- Stage 1: Rust 加速核构建（aicivs_core） ---
FROM rust:1.83-slim-bookworm AS rust-builder

WORKDIR /build
COPY native/aicivs_core ./native/aicivs_core

# 编译 aicivs_core Python 3.11 wheel；若处于离线/受限网络无法拉取 crates.io 或 maturin，
# 则优雅跳过并保留空 /wheels，运行阶段自动回退纯 Python 实现（AICIVS_ACCEL=auto）。
RUN mkdir -p /wheels \
    && ( \
        apt-get update \
        && apt-get install -y --no-install-recommends python3 python3-pip python3-dev \
        && pip3 install --no-cache-dir --break-system-packages "maturin>=1.5,<2.0" \
        && cd /build/native/aicivs_core \
        && maturin build --release --interpreter python3 --out /wheels \
    ) || echo "[docker-build] 警告：Rust 加速核构建失败（可能处于离线/网络受限环境），将回退纯 Python 模式"

# --- Stage 2: 生产运行镜像 ---
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    AICIVS_HOST=0.0.0.0 \
    AICIVS_SAAS_DB=/app/data/saas.db \
    AICIVS_PROGRESSIVE_EXPERIMENT=1 \
    AICIVS_ACCEL=auto

WORKDIR /app

# 安装生产必需依赖（Excel 导入导出、图像处理、数值计算、PDF 导出）
COPY requirements-prod.txt ./requirements-prod.txt
RUN pip install --no-cache-dir -r requirements-prod.txt

# 安装 Rust 加速核 wheel（若构建阶段因离线跳过，则运行时自动回退纯 Python）
COPY --from=rust-builder /wheels /tmp/wheels
RUN if ls /tmp/wheels/*.whl >/dev/null 2>&1; then \
        pip install --no-cache-dir /tmp/wheels/*.whl; \
    else \
        echo "[docker-build] 未找到 aicivs_core wheel，运行时将自动回退纯 Python 引擎"; \
    fi \
    && rm -rf /tmp/wheels

# 复制应用代码与前端静态资源（排除本地敏感数据由运行期挂载提供）
COPY backend/ ./backend/
COPY config/ ./config/
COPY frontend/ ./frontend/
COPY index.html ./index.html
COPY admin.html ./admin.html

# 创建数据与日志持久化目录及非 root 运行用户
RUN mkdir -p /app/data /app/logs \
    && groupadd --system aicivs \
    && useradd --system --gid aicivs --create-home --home-dir /home/aicivs aicivs \
    && chown -R aicivs:aicivs /app

USER aicivs

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import sys, urllib.request; r = urllib.request.urlopen('http://127.0.0.1:8080/api/v1/health', timeout=3); sys.exit(0 if r.status == 200 else 1)"

CMD ["python", "backend/server.py", "8080", "0.0.0.0"]
