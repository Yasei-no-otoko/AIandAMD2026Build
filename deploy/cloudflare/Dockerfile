# syntax=docker/dockerfile:1.7
FROM python:3.11.17-slim-bookworm@sha256:8fb0b110b022c70cbe09d3ff1fb313654f31f9c814abb0d48180af56d906a199

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false

WORKDIR /app
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && useradd --create-home --uid 10001 streamlit

# BIZ UD Gothic v1.051, installed at the supplied badge renderer's Linux path.
RUN install -d -m 0755 /usr/share/fonts/truetype/fonts-morisawa-bizud-gothic
ADD --chmod=0644 --checksum=sha256:7d2b48d84ef4e65c9f85bcf65fb1fb41c92b134be641fab6a7141d597c9a92b0 \
    https://raw.githubusercontent.com/googlefonts/morisawa-biz-ud-gothic/18934af56b9c003ca58c54bffbf226848cb11032/fonts/ttf/BIZUDGothic-Regular.ttf \
    /usr/share/fonts/truetype/fonts-morisawa-bizud-gothic/BIZUDGothic-Regular.ttf
ADD --chmod=0644 --checksum=sha256:c686d1b05b36d98473d98f67e74e96048a5ad6695de143111b8328b78900006e \
    https://raw.githubusercontent.com/googlefonts/morisawa-biz-ud-gothic/18934af56b9c003ca58c54bffbf226848cb11032/fonts/ttf/BIZUDGothic-Bold.ttf \
    /usr/share/fonts/truetype/fonts-morisawa-bizud-gothic/BIZUDGothic-Bold.ttf
ADD --chmod=0644 --checksum=sha256:e753d7155d53c747d037a445e584c8ecfca6dd79846db610417e282a736b28bc \
    https://raw.githubusercontent.com/googlefonts/morisawa-biz-ud-gothic/18934af56b9c003ca58c54bffbf226848cb11032/OFL.txt \
    /usr/share/fonts/truetype/fonts-morisawa-bizud-gothic/OFL.txt

COPY app.py exports.py import_adapter.py llm.py render.py rules.py schemas.py ./
COPY templates/ ./templates/
COPY demo/provided/badge_render.py ./demo/provided/
COPY demo/provided/badge/badge_spec.json ./demo/provided/badge/
COPY demo/provided/data/event.json demo/provided/data/roster_v1.csv demo/provided/data/roster_v2.csv ./demo/provided/data/

USER streamlit
EXPOSE 8080
CMD ["python", "-m", "streamlit", "run", "app.py", "--server.address", "0.0.0.0", "--server.port", "8080", "--server.headless", "true"]
