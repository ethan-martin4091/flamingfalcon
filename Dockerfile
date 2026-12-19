FROM python:3.11-slim
WORKDIR /app
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project
COPY hermes_trading ./hermes_trading
# State is seeded from the image into the persistent volume at /app/state on first boot.
COPY state/goal.yaml state/strategy.yaml ./state_seed/
RUN mkdir -p /app/state
ENV HERMES_TRADING_MODE=paper
ENV PYTHONUNBUFFERED=1
CMD ["uv", "run", "--frozen", "python", "-m", "hermes_trading.run"]
