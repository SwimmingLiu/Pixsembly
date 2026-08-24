FROM node:20-bookworm-slim

WORKDIR /opt/pixsembly/runner

COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts \
    && npx playwright install --with-deps chromium \
    && npm cache clean --force

COPY webgl-runner.mjs ./

ENV NODE_ENV=production
USER node
ENTRYPOINT ["node", "/opt/pixsembly/runner/webgl-runner.mjs"]
