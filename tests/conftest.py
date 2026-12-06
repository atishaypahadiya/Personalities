import pytest


@pytest.fixture(autouse=True)
def no_retry_waits(monkeypatch):
    """Server calls retry after real waits of up to 20 s; tests that fail a call shouldn't sit through them."""
    from council import llm
    monkeypatch.setattr(llm, "retry_delay", lambda attempt: 0)
