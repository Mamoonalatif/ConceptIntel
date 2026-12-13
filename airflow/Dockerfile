FROM apache/airflow:2.10.5-python3.11

USER root
RUN apt-get update && apt-get install -y --no-install-recommends libmagic1 \
 && rm -rf /var/lib/apt/lists/*
USER airflow

# The backend gets its OWN virtualenv: Airflow 2.10 needs SQLAlchemy < 2 while the backend pins 2.0, so
# sharing one environment would break one of them. The DAG tasks run in this venv (ExternalPythonOperator).
# Lean on purpose: easyocr (pulls in torch, several GB) is only used for OCR on uploads, never by the
# scheduled jobs; pytest/pytesseract are not needed either.
COPY backend/requirements.txt /tmp/requirements.txt
RUN grep -v '^\s*#' /tmp/requirements.txt | grep -viE '^(easyocr|pytest|pytesseract|python-magic-bin)' > /tmp/req-lean.txt \
 && python -m venv /home/airflow/backend-venv \
 && /home/airflow/backend-venv/bin/pip install --no-cache-dir -r /tmp/req-lean.txt
