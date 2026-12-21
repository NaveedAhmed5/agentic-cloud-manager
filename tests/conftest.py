"""Test configuration: unit tests always use the mock LLM and never call a live API."""

import os

import pytest

import src.config  # noqa: F401  (loads .env first, so the override below wins)


@pytest.fixture(autouse=True, scope="session")
def force_mock_llm():
    old = os.environ.get("USE_MOCK_LLM")
    os.environ["USE_MOCK_LLM"] = "true"
    yield
    if old is None:
        os.environ.pop("USE_MOCK_LLM", None)
    else:
        os.environ["USE_MOCK_LLM"] = old
