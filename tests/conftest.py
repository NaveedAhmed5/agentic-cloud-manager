"""Test configuration.

- Unit tests always use the mock LLM and never call a live API.
- Policy checks use the real OPA when the opa binary is available; otherwise the Python copy of the
  rules (OPA_BACKEND=python). test_opa_matches_python_reference is skipped in that case.
"""

import os

import pytest

import src.config  # noqa: F401  (loads .env first, so the overrides below win)
from src.opa_engine import find_opa_binary


@pytest.fixture(autouse=True, scope="session")
def force_mock_llm_and_opa_backend():
    saved = {k: os.environ.get(k) for k in ("USE_MOCK_LLM", "OPA_BACKEND")}
    os.environ["USE_MOCK_LLM"] = "true"
    os.environ["OPA_BACKEND"] = "opa" if find_opa_binary() else "python"
    yield
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
