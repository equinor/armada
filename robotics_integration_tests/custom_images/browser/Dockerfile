# The browser a user of the suite sits at, served over Playwright's websocket.
# The version is that of the driver in the Python package, given when building:
# a client only connects to a server of its own version.
ARG PLAYWRIGHT_VERSION
FROM mcr.microsoft.com/playwright:v${PLAYWRIGHT_VERSION}-noble
ARG PLAYWRIGHT_VERSION
# The base image includes neither Microsoft Edge nor the Playwright server.
RUN npm install --global playwright-core@${PLAYWRIGHT_VERSION} \
    && playwright-core install msedge
USER pwuser
WORKDIR /home/pwuser
EXPOSE 3000
# Edge uses Playwright's Chromium driver; launch.json selects the msedge channel.
ENTRYPOINT ["playwright-core", "launch-server", "--browser", "chromium", "--config", "/etc/armada-browser/launch.json"]
