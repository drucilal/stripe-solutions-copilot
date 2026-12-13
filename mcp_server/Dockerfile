FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.5 /uv /usr/local/bin/uv

RUN useradd --create-home --shell /bin/sh app
WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
COPY policies ./policies
RUN uv sync --frozen --no-dev

USER app
EXPOSE 8765
ENTRYPOINT ["uv", "run", "--no-sync", "python", "-m", "policy_gateway"]
CMD ["--policy", "policies/stripe-sandbox.yaml", "--upstream-url", "https://mcp.stripe.com", "--upstream-token-env", "STRIPE_AGENT_API_KEY"]
