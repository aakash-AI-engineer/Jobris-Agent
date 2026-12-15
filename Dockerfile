FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOST=0.0.0.0 \
    PORT=8765 \
    HEADLESS=true

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && playwright install chromium \
    && playwright install-deps chromium

COPY config.py db.py pitch_generator.py wellfound_agent.py dashboard.py main.py ./
COPY web ./web

EXPOSE 8765

CMD ["python", "main.py", "--ui", "--no-browser", "--host", "0.0.0.0"]
