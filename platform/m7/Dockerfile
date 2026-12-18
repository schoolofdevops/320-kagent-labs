# Build context: the python/ directory from kagent v1.0.2, with this lab's
# adapter.py and reviewer.py copied into m7/ before building.
FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim
WORKDIR /app
ENV UV_PYTHON_PREFERENCE=only-managed UV_PYTHON_INSTALL_DIR=/python
COPY . /app
RUN uv sync --locked --no-dev --package kagent-langgraph && uv cache clean
# kagent-core imports FastAPI unconditionally; the narrowed workspace install
# does not include it. Match the version in the v1.0.2 workspace lock.
RUN uv pip install --python /app/.venv/bin/python fastapi==0.162.0 \
    && /app/.venv/bin/python -c 'import kagent.core; import kagent.langgraph'
ENV PYTHONPATH=/app/m7
CMD ["uv", "run", "--locked", "--no-sync", "--package", "kagent-langgraph", "/app/m7/adapter.py"]
