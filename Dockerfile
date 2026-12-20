# WiseWatch in one container:  docker compose up --build
FROM python:3.12-slim

# libraries OpenCV needs
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# the CPU build of PyTorch: the normal Linux one brings several GB of GPU files
RUN pip install --no-cache-dir torch torchvision --index-url https://download.pytorch.org/whl/cpu
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

RUN useradd --create-home wisewatch && chown wisewatch /app
COPY --chown=wisewatch . .
USER wisewatch

# the port must be reachable from outside the container, and there is no browser in here to open
ENV WISEWATCH_HOST=0.0.0.0 WISEWATCH_PORT=8000 WISEWATCH_NO_BROWSER=1 YOLO_CONFIG_DIR=/tmp PYTHONUNBUFFERED=1
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=120s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz')"
CMD ["python", "-m", "app"]
