FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

RUN useradd --uid 10001 --create-home workeruser \
    && mkdir -p /var/lib/eduad/artifacts \
    && chown -R workeruser:workeruser /app /var/lib/eduad

COPY --chown=workeruser:workeruser tasks.py run_worker.py .

USER 10001
CMD ["python", "run_worker.py"]