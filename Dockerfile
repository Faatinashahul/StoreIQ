FROM python:3.11-slim

# System deps — ffmpeg for video streaming + OpenCV deps
RUN apt-get update && apt-get install -y \
    ffmpeg \
    libgl1 \
    libglib2.0-0 \
    libsm6 \
    libxext6 \
    libxrender1 \
    curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Python deps
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY app/        ./app/
COPY pipeline/   ./pipeline/
COPY dashboard/  ./dashboard/
COPY tests/      ./tests/
COPY docs/       ./docs/
COPY data/pos_transactions.csv ./data/pos_transactions.csv
COPY data/sample_events.jsonl  ./data/sample_events.jsonl
COPY data/store_layout.json    ./data/store_layout.json

# Create directories
RUN mkdir -p data/events

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
