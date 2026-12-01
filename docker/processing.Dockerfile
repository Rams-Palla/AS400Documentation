FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends doxygen graphviz fonts-dejavu-core && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/as400
COPY requirements*.txt ./
RUN pip install --no-cache-dir -r requirements-azure-shared.txt
COPY app ./app
COPY blueprints ./blueprints
RUN useradd -m processor
USER processor
ENTRYPOINT ["python", "-m", "app.job"]
