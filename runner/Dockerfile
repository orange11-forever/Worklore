FROM node:22-bookworm-slim
COPY run.mjs /opt/worklore/run.mjs
WORKDIR /work
ENTRYPOINT ["node","--disable-warning=ExperimentalWarning","--experimental-vm-modules","/opt/worklore/run.mjs"]
