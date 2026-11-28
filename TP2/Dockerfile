FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DIR_DATOS=/app/data

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ ./app/
COPY tests/ ./tests/
COPY mediciones/ ./mediciones/
COPY pytest.ini .

EXPOSE 8000

# Forma "exec" (lista JSON): python es el PID 1 y recibe el SIGTERM de
# `docker stop` directamente. Con la forma shell lo recibiría /bin/sh.
CMD ["python", "-m", "app.main"]
