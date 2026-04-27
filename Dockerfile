FROM python:3.11-slim

# Minimal, production-friendly defaults
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Install deps first (better caching)
COPY requirements.txt /app/requirements.txt
RUN pip install --upgrade pip && pip install -r /app/requirements.txt

# Runtime entrypoint
COPY hd_register.py /app/hd_register.py

# Run as non-root
RUN useradd -r -u 10001 -g nogroup hdagent
USER hdagent

ENTRYPOINT ["python", "/app/hd_register.py"]

