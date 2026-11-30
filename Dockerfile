FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 WARDROBE_DATA=/data U2NET_HOME=/data/models
RUN apt-get update && apt-get install -y --no-install-recommends curl && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# Pre-download the background-removal model so first run works offline.
RUN U2NET_HOME=/opt/models python -c "from rembg import new_session; new_session('u2net')"
ENV U2NET_HOME=/opt/models
COPY pyproject.toml .
COPY wardrobe ./wardrobe
RUN pip install --no-cache-dir --no-deps .
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD curl -fs http://localhost:8000/healthz || exit 1
CMD ["uvicorn", "wardrobe.app:app", "--host", "0.0.0.0", "--port", "8000"]
