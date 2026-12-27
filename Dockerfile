FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py db.py catalog_seed.py payments_mp.py shipping_envia.py mailer.py totp_auth.py certificate_pdf.py artwork_crop.py ./
COPY templates/ ./templates/
COPY static/ ./static/
COPY scripts/ ./scripts/
COPY img/ ./img/

RUN useradd --create-home --shell /bin/bash appuser \
    && mkdir -p /app/data /app/uploads /app/static/thumbs \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

CMD ["sh", "-c", "python scripts/build_thumbs.py && exec gunicorn --workers 2 --bind 0.0.0.0:8000 --timeout 60 app:app"]
