FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt "waitress>=3.0.2,<4"
COPY app.py migration.py docker_entrypoint.py ./
COPY templates/ templates/
COPY static/ static/
USER 10001:10001
EXPOSE 5000
HEALTHCHECK --interval=15s --timeout=4s --start-period=10s --retries=3 CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5000/operation-status', timeout=3).close()"]
CMD ["python", "docker_entrypoint.py"]
