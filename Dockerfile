FROM node:24-bookworm-slim AS frontend-build
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.11-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    OPENCV_LOG_LEVEL=SILENT \
    OPENCV_FFMPEG_LOGLEVEL=-8
WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 --user-group parkview \
    && install -d -o parkview -g parkview /app/data

COPY backend/requirements.txt backend/constraints.txt ./backend/
COPY ml/requirements.txt ./ml/
RUN python -m pip install --no-cache-dir -r backend/requirements.txt -c backend/constraints.txt

COPY backend/ ./backend/
COPY ml/parkview_ml/ ./ml/parkview_ml/
COPY ml/weights/yolo11n.onnx ./ml/weights/
COPY ml/zones/mn-forest-lake.json ./ml/zones/
COPY ml/tests/fixtures/ ./ml/tests/fixtures/
COPY --from=frontend-build /app/frontend/dist ./frontend/dist

USER parkview
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000"]
