FROM python:3.12-slim
WORKDIR /srv
COPY pyproject.toml ./
COPY app ./app
RUN pip install --no-cache-dir .
CMD ["sh", "-c", "python -m app.sandbox.seed && uvicorn app.api.main:app --host 0.0.0.0 --port 8000"]
