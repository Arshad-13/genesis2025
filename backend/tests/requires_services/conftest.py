"""These tests need real services: drop the unreachable-host overrides from tests/conftest.py so that
backend/.env (or the code defaults) apply. Run with: pytest tests/requires_services"""
import os

for _name in ("DB_HOST", "DB_PORT", "DB_MAX_RETRIES", "DB_RETRY_DELAY", "MARKET_INGESTOR_HOST", "MARKET_INGESTOR_PORT"):
    os.environ.pop(_name, None)
