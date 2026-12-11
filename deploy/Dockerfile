FROM mcr.microsoft.com/playwright/python:v1.65.3-noble@sha256:480ed4660a817474a498c4d4f8cd58871a6d4354e57aa048d8ed53c3f2cc17f6

WORKDIR /app
COPY pyproject.toml README.md LICENSE THIRD_PARTY_NOTICES.txt ./
COPY src/ ./src/
RUN python -m pip install --no-cache-dir '.[browser]' 'playwright==1.65.3' \
    && useradd --create-home --user-group --uid 10001 lidl-mcp \
    && install -d -o lidl-mcp -g lidl-mcp -m 0700 /var/lib/lidl-mcp \
    && install -o lidl-mcp -g lidl-mcp -m 0600 /dev/null /var/lib/lidl-mcp/.volume

ENV HOME=/home/lidl-mcp XDG_DATA_HOME=/var/lib/lidl-mcp PYTHONDONTWRITEBYTECODE=1
USER lidl-mcp
CMD ["lidl-plus-mcp", "serve", "--live", "--transport", "streamable-http", "--browser-account-link"]
