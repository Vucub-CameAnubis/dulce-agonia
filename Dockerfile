FROM python:3.11-slim

WORKDIR /app

# Instalar dependencias
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copiar aplicación
COPY . .

# Variables de entorno
ENV PYTHONUNBUFFERED=1
ENV DB_PATH=/app/data/dulce_agonia.db

# Directorio para volumen persistente de base de datos
RUN mkdir -p /app/data

EXPOSE 5000

CMD ["gunicorn", "--workers=2", "--bind=0.0.0.0:5000", "app:app"]
