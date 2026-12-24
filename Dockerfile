# Smart3W MCP Server - Docker image
# =============================================================================
# Build: docker build -t smart3w-mcp .
# Run:   docker run -p 50826:50826 -e SMART3W_HOST=0.0.0.0 -e SMART3W_AUTH_TOKEN=<随机token> smart3w-mcp
# =============================================================================

# ---------- Rust 加速后端构建阶段 ----------
# 编译独立 sidecar 二进制（HTML→Markdown / PDF / XLSX / CSV），
# 运行时由 smart3w_rust.py 通过子进程调用；缺失时自动回退纯 Python。
FROM rust:1-slim-bookworm AS rustbuild
WORKDIR /build
COPY rust/ ./rust/
RUN cd rust && cargo build --release --locked

FROM python:3.12-slim-bookworm

# 构建信息（可选）：
# docker build --build-arg SMART3W_BUILD_COMMIT=$(git rev-parse --short HEAD) \
#              --build-arg SMART3W_BUILD_TIME=$(date -u +%Y-%m-%dT%H:%M:%SZ) .
ARG SMART3W_BUILD_COMMIT=unknown
ARG SMART3W_BUILD_TIME=unknown
# 非 root 运行用户（可用 build-arg 覆盖以对齐宿主机挂载目录属主）
ARG SMART3W_UID=10001
ARG SMART3W_GID=10001

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

LABEL org.opencontainers.image.title="Smart3W MCP Server"
LABEL org.opencontainers.image.description="Web search & scraping via MCP (SearXNG + Python HTTP/curl + Chrome)"
LABEL org.opencontainers.image.licenses="MIT"
LABEL org.opencontainers.image.source="https://github.com/kid941005/smart3w"

# --------------------------------------------------------------------------
# Install system dependencies: OCR engine + curl + Chrome for scrapling
# Python HTTP 抓取器使用容器内 Python 的 httpx；curl 作为回退
# --------------------------------------------------------------------------
RUN apt-get update && apt-get install -y --no-install-recommends \
    tesseract-ocr \
    tesseract-ocr-eng \
    tesseract-ocr-chi-sim \
    curl \
    ca-certificates \
    gnupg \
    && rm -rf /var/lib/apt/lists/*

# Install Google Chrome Stable
RUN curl -fsSL https://dl.google.com/linux/linux_signing_key.pub \
    | gpg --dearmor -o /usr/share/keyrings/google-chrome.gpg \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/google-chrome.gpg] https://dl.google.com/linux/chrome/deb/ stable main" \
    > /etc/apt/sources.list.d/google-chrome.list \
    && apt-get update && apt-get install -y --no-install-recommends \
    google-chrome-stable \
    && rm -rf /var/lib/apt/lists/*

# 创建非 root 用户；Chrome 默认沙箱依赖此用户而非 root
RUN groupadd --gid "${SMART3W_GID}" smart3w \
    && useradd --uid "${SMART3W_UID}" --gid smart3w --create-home --shell /usr/sbin/nologin smart3w

# --------------------------------------------------------------------------
# Install Python dependencies
# --------------------------------------------------------------------------
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# --------------------------------------------------------------------------
# Install smart3w（与 wheel 相同的打包路径，顺带验证 package-data 是否完整）
# --------------------------------------------------------------------------
COPY pyproject.toml README.md MANIFEST.in LICENSE ./
COPY scripts/ ./scripts/
# 通配符复制所有顶层模块，避免新增 smart3w_*.py 时遗漏导致 pip install . 失败
COPY mcp_server.py smart3w_*.py ./
COPY eval/ ./eval/
COPY smart3w_mcp_tools/ ./smart3w_mcp_tools/

# 从构建阶段复制 Rust 二进制
COPY --from=rustbuild /build/rust/target/release/smart3w-rs /usr/local/bin/smart3w-rs

RUN chmod +x scripts/fetch.sh && pip install --no-cache-dir --no-deps . \
    && python -c "import mcp_server" \
    && mkdir -p /data/profiles /data/jobs \
    && chown -R smart3w:smart3w /app /data/profiles /data/jobs

# --------------------------------------------------------------------------
# Runtime
# --------------------------------------------------------------------------
# 默认只监听容器内回环地址，避免无意暴露。bridge 网络下需要 -p 映射对外时，
# 必须显式设置 SMART3W_HOST=0.0.0.0，并同时配置 SMART3W_AUTH_TOKEN（至少 16 字符）；
# 未配置 token 时服务 fail-closed 拒绝启动（本机开发可显式 SMART3W_ALLOW_INSECURE=1）。
ENV SMART3W_HOST=127.0.0.1
ENV SMART3W_PORT=50826
ENV SMART3W_TIMEOUT=30
ENV SMART3W_RS_BIN=/usr/local/bin/smart3w-rs
# WebUI 保存的配置默认落到持久化目录；Compose 无需再显式传路径。
ENV SMART3W_BUILD_COMMIT=${SMART3W_BUILD_COMMIT} \
    SMART3W_BUILD_TIME=${SMART3W_BUILD_TIME} \
    HOME=/home/smart3w \
    SMART3W_PROVIDER_CONFIG_FILE=/data/jobs/provider_config.json \
    SMART3W_JOB_STATE=/data/jobs/jobs.json \
    SMART3W_PROVIDER_HEALTH_FILE=/data/jobs/provider_health.json \
    SMART3W_PROFILE_DIR=/data/profiles \
    SMART3W_CHROME=/opt/google/chrome/chrome \
    SMART3W_CHROME_PATH=/opt/google/chrome/chrome

EXPOSE 50826

USER smart3w

CMD ["smart3w-mcp"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python3 /app/scripts/healthcheck.py || exit 1
