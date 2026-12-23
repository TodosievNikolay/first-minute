# Two images from one file, see DEPLOY.md:
#   page    the web page. Small, always on, holds the reports.
#   player  plays the games. Has Chrome, runs only while there is something to play, holds nothing.

FROM python:3.13-slim-bookworm AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /srv
# Neither of them needs to be root. The user's home is where Chrome keeps what it can't do without.
RUN useradd --create-home bot
ENV HOME=/home/bot
COPY pyproject.toml README.md LICENSE ./
COPY firstminute ./firstminute
RUN pip install --no-cache-dir .
COPY deploy/start.sh /usr/local/bin/start.sh
RUN sed -i 's/\r$//' /usr/local/bin/start.sh && chmod +x /usr/local/bin/start.sh
ENTRYPOINT ["start.sh"]
EXPOSE 8080

FROM base AS player
# Google's Chrome and not Chromium, because players have it: some sounds and videos only play there.
# The fonts are for games that use the ones every computer has, and for texts in other scripts.
# Playwright's own Node needs libatomic1, which this small Debian doesn't have.
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 \
    && playwright install --with-deps chrome \
    && apt-get install -y --no-install-recommends fonts-liberation fonts-noto-color-emoji fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*
ENV FIRSTMINUTE_NO_GRAPHICS_CARD=1
CMD ["python", "-m", "firstminute", "player", "--port", "8080"]

FROM base AS page
RUN mkdir /data && chown bot:bot /data
ENV FIRSTMINUTE_RUNS=/data
CMD ["python", "-m", "firstminute", "serve", "--public", "--port", "8080"]
