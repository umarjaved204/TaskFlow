# A virtual screen with a real browser and a real terminal, so that nothing of the desktop is recorded.
FROM mcr.microsoft.com/playwright:v1.66.1-noble
COPY --from=docker:29-cli /usr/local/bin/docker /usr/local/bin/docker
RUN apt-get update && apt-get install --yes --no-install-recommends \
    ffmpeg fonts-jetbrains-mono jq python3 xdotool xterm xvfb && rm -rf /var/lib/apt/lists/*
WORKDIR /video
RUN npm install --prefix /opt/recorder playwright@1.66.1
