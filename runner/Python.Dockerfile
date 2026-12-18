FROM python:3.12-slim-bookworm
RUN python -m pip install --no-cache-dir pytest==9.2.0
