FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.txt requirements-web.txt ./
RUN pip install --no-cache-dir -r requirements-web.txt \
    && useradd --no-create-home --uid 10001 appuser

COPY app.py hosted.py gemini.py chatgpt.py documents.py estimates.py net.py ./
COPY web ./web
USER appuser
EXPOSE 8000

CMD ["sh", "-c", "exec gunicorn --bind \"0.0.0.0:${PORT:-8000}\" --workers 1 --threads 8 --timeout 45 hosted:application"]
