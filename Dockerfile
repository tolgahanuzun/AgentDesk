FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 AGENTDESK_DATA_DIR=/state
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN python -m pip install --no-cache-dir '.[server,postgres,production]' &&     adduser --disabled-password --gecos '' --uid 10001 agentdesk &&     install -d -m 0700 -o agentdesk -g agentdesk /state
USER 10001:10001
EXPOSE 8100
CMD ["gunicorn","agentdesk.wsgi:application","--bind","0.0.0.0:8100","--workers","2","--timeout","55"]
