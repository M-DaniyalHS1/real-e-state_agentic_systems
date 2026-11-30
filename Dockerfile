# Dockerfile: the recipe for packing the app into a container (a small,
# self-contained Linux box), so it runs the same on any computer.
# Used by docker-compose.yml ("docker compose up" builds this for the "api" service).

# Start from a slim Linux image that already has Python 3.12.
FROM python:3.12-slim
# Work inside the /srv folder in the container.
WORKDIR /srv
# Copy the list of required packages, then the app's code.
COPY pyproject.toml ./
COPY app ./app
# Install the app and everything it needs.
RUN pip install --no-cache-dir .
# When the container starts: fill the database with the pretend agency,
# then start the web server on port 8000.
CMD ["sh", "-c", "python -m app.sandbox.seed && uvicorn app.api.main:app --host 0.0.0.0 --port 8000"]
