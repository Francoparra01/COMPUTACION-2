FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    LANG=C.UTF-8 \
    TERM=xterm-256color

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY config.json .
COPY src/ ./src/
COPY tests/ ./tests/

# Forma exec: python es el proceso principal del contenedor y recibe
# directamente el SIGTERM de `docker stop` (y el resto de las señales).
CMD ["python", "src/main.py"]
