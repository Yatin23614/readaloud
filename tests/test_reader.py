"""Retries and error messages, with the voice service replaced by a stand-in."""
import asyncio
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture
def ra(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    import readaloud

    monkeypatch.setattr(readaloud.time, "sleep", lambda s: None)
    return readaloud


@pytest.fixture
def reader(ra):
    r = ra.Reader.__new__(ra.Reader)  # no sound card needed
    r.session, r.loop = 1, asyncio.new_event_loop()
    threading.Thread(target=r.loop.run_forever, daemon=True).start()
    yield r
    r.loop.call_soon_threadsafe(r.loop.stop)


def service(ra, monkeypatch, *results):
    calls = []

    async def fake(text, cfg):
        calls.append(text)
        result = results[min(len(calls), len(results)) - 1]
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(ra, "synthesize", fake)
    return calls


def test_a_dropped_request_is_retried(ra, reader, monkeypatch):
    calls = service(ra, monkeypatch, ConnectionResetError("dropped"), TimeoutError(), (b"mp3", []))
    assert reader._fetch(1, "hi", {}) == (b"mp3", [])
    assert len(calls) == 3


def test_gives_up_after_three(ra, reader, monkeypatch):
    calls = service(ra, monkeypatch, ConnectionResetError("dropped"))
    with pytest.raises(ConnectionResetError):
        reader._fetch(1, "hi", {})
    assert len(calls) == ra.TRIES


def test_unreadable_text_is_not_retried(ra, reader, monkeypatch):
    calls = service(ra, monkeypatch, ra.edge_tts.exceptions.NoAudioReceived("none"))
    with pytest.raises(ra.edge_tts.exceptions.NoAudioReceived):
        reader._fetch(1, "hi", {})
    assert len(calls) == 1


def test_messages_name_the_cause(ra):
    assert "language" in ra.explain_error(ra.edge_tts.exceptions.NoAudioReceived("x"))
    assert "slow" in ra.explain_error(TimeoutError())
    assert "connect" in ra.explain_error(ConnectionRefusedError())
    assert "WebSocketError" in ra.explain_error(ra.edge_tts.exceptions.WebSocketError("x"))
