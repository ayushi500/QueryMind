FROM python:3.12-slim
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY eval ./eval
COPY knowledge ./knowledge
COPY db ./db
# tests are not shipped in the runtime image; run them on the host (pytest) where Postgres is published on :5432
RUN useradd --create-home --uid 10001 appuser && mkdir -p /srv/eval/results && chown -R appuser /srv/eval/results
USER appuser
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
