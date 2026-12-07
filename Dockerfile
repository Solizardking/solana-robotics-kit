FROM python:3.12-slim
WORKDIR /app
COPY robosite/requirements.txt robosite/requirements.txt
RUN pip install --no-cache-dir -r robosite/requirements.txt
COPY robosite robosite
CMD ["sh", "-c", "uvicorn robosite.server:app --host 0.0.0.0 --port ${PORT:-8080}"]
