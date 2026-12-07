import pytest


@pytest.fixture(autouse=True)
def no_retry_waits(monkeypatch):
    """Server calls retry after real waits of up to 20 s; tests that fail a call shouldn't sit through them."""
    from council import llm
    monkeypatch.setattr(llm, "retry_delay", lambda attempt: 0)


@pytest.fixture(autouse=True)
def word_embedder(monkeypatch):
    """The real embedder loads a model from disk; tests get a word-overlap stand-in unless they ask for it."""
    import numpy as np

    from council import embed, recruiter

    def cosines(texts):
        sets = [recruiter.words(t) for t in texts]
        return np.array([[len(a & b) / len(a | b) if a and b else 0.0 for b in sets] for a in sets])
    monkeypatch.setattr(embed, "cosines", cosines)
