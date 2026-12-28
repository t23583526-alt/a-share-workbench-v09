FROM python:3.11-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai

RUN apt-get update && apt-get install -y --no-install-recommends \
    tzdata curl \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt

COPY backend ./backend
COPY frontend ./frontend
RUN mkdir -p /app/data

EXPOSE 8000

# 首次启动若数据库不存在，则自动拉取最新实盘前复权日线并回放初始化后再启动服务
CMD ["sh", "-c", "if [ ! -f /app/data/workbench_v09.db ]; then python backend/seed_mock_data.py --mode live; fi && uvicorn backend.api_server:app --host 0.0.0.0 --port 8000"]
