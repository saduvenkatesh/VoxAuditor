FROM python:3.11-slim

# Set work directory
WORKDIR /app

# Prevent Python from writing .pyc files and enable unbuffered logging
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

# Install system dependencies (e.g., for building some C-extensions if needed)
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

# Copy requirements and install (CPU-only PyTorch to keep image small & fast)
# Note: we copy the requirements from the root folder
COPY requirements.txt .
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu && \
    pip install --no-cache-dir -r requirements.txt

# Install gunicorn for production serving
RUN pip install --no-cache-dir gunicorn

# Copy all python source code (services, shared)
COPY services/ ./services/
COPY shared/ ./shared/

# Ensure SQLite DB exists even on fresh clones (reviews.db is gitignored)
RUN test -f /app/shared/reviews.db || python /app/shared/database.py

# Command will be overridden by docker-compose for each microservice
CMD ["gunicorn", "-k", "uvicorn.workers.UvicornWorker", "-w", "2", "-b", "0.0.0.0:8000", "main:app"]
