FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MEMBEROPS_DB=/data/memberops.sqlite3

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --system --uid 10001 --user-group memberops \
    && install -d -o memberops -g memberops /data
COPY memberops ./memberops
USER memberops
EXPOSE 8000
CMD ["python", "-m", "memberops", "serve", "--host", "0.0.0.0"]
