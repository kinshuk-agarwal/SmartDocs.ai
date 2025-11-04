FROM python:3.10-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Install system dependencies
RUN apt-get update && apt-get install -y \
    build-essential \
    gcc \
    g++ \
    && rm -rf /var/lib/apt/lists/*

# Upgrade pip and set longer timeout
RUN pip install --upgrade pip
RUN pip config set global.timeout 300

# Copy requirements and install with retries and longer timeout
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir --timeout 300 --retries 5 -r /app/requirements.txt

# Copy application code
COPY . /app

EXPOSE 8000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]

