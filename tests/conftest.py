"""Suite-wide guard: no test reaches the Claude CLI.

Every Claude call goes through ``structured.query``; a test that wants a call
patches it (or something above it) itself.
"""

import pytest

from backend.llm import structured


@pytest.fixture(autouse=True)
def no_claude_call(monkeypatch):
    def refuse(*args, **kwargs):
        # pytest.fail raises a BaseException, which no ``except Exception`` swallows.
        pytest.fail("a test reached the Claude CLI (structured.query); patch the call")

    monkeypatch.setattr(structured, "query", refuse)
