# The API (gunicorn) image. ffmpeg is here for the audio processing of the next phase.
FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app
# HOME: gunicorn keeps its control socket there, and the container runs as an arbitrary uid
ENV UV_PROJECT_ENVIRONMENT=/venv UV_COMPILE_BYTECODE=1 PATH=/venv/bin:$PATH PYTHONUNBUFFERED=1 HOME=/tmp
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY . .

EXPOSE 8000
CMD ["sh", "-c", "python manage.py migrate --noinput && python manage.py collectstatic --noinput -v 0 && exec gunicorn config.wsgi --bind 0.0.0.0:8000 --workers 3 --threads 8 --timeout 120"]
