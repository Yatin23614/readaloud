import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from voice_prompt import match  # noqa: E402


@pytest.mark.parametrize("prompt, voice", [
    ("calm Indian woman", "en-IN-NeerjaNeural"),
    ("deep older Indian man", "en-IN-PrabhatNeural"),
    ("cheerful Indian lady", "en-IN-NeerjaExpressiveNeural"),
    ("Hindi woman", "hi-IN-SwaraNeural"),
    ("a slow Tamil storyteller, male", "ta-IN-ValluvarNeural"),
    ("dadi telling a bedtime story in Hindi", "hi-IN-SwaraNeural"),
    ("fast", "en-IN-NeerjaNeural"),  # no language given: an Indian voice
])
def test_picks_voice(prompt, voice):
    assert match(prompt).voice == voice


def test_tone_sets_speed_and_pitch():
    m = match("slow deep man")
    assert (m.rate, m.pitch) == (-20, -15)
    assert match("very slow").rate == -30
    assert match("a bit slow").rate == -10
    assert match("not too fast").rate == 0


def test_limits():
    m = match("very slow sleepy elderly grandfather deep bass low old bedtime")
    assert m.rate == -50 and m.pitch == -50


@pytest.mark.parametrize("prompt", ["", "xyzzy", "very", "read this to us"])
def test_not_understood(prompt):
    assert match(prompt) is None


def test_language_not_in_the_list():
    assert match("french woman", [{"name": "en-IN-NeerjaNeural", "gender": "Female", "locale": "en-IN"}]) is None
