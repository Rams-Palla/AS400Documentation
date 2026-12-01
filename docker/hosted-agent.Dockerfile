FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONNOUSERSITE=1
WORKDIR /app
COPY requirements-core.txt requirements-hosted.txt ./
RUN pip install --no-cache-dir -r requirements-hosted.txt
COPY app ./app
COPY blueprints ./blueprints
RUN useradd --create-home --uid 1000 agent
USER agent
EXPOSE 8088
ENTRYPOINT ["python", "-m", "app.hosted_agent"]
