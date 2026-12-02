FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 NEXA_DB=/data/workspace.sqlite3
WORKDIR /opt/nexa
RUN useradd --system --home-dir /data --create-home nexa
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/ backend/
COPY frontend/ frontend/
USER nexa
VOLUME ["/data"]
EXPOSE 8000
CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--limit-concurrency", "60", "--ws-max-size", "16384"]
