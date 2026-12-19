FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    ONPOST_UPLOAD_DIR=/app/uploads \
    ONPOST_RESULT_DIR=/app/results

WORKDIR /app

# 不装任何 apt 包：Pillow 官方有 manylinux wheel，healthcheck 用 Python 自带 urllib，
# pandoc 由 pypandoc-binary 提供（自带静态二进制，wheel 形式）。
# build 阶段只依赖 pip 官方源，无需 apt。
COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir -r /app/backend/requirements.txt

COPY backend/ /app/backend/
COPY frontend/ /app/frontend/

RUN mkdir -p /app/uploads /app/results

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3)" || exit 1

WORKDIR /app/backend
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
