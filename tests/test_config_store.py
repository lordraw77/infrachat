import pytest
from dotenv import dotenv_values

import config_store as cs


@pytest.mark.parametrize("value", ["it's", "pa'ss\"or\\d#x y", "plain#hash", "sp ace", "q'`;|&", "tail\\",
                                   "a\\\\b c", "C:\\path with space", "cost $5 only", "x$y#z"])
def test_values_round_trip_through_the_env_file(value):
    cs.set_env({"SECRET": value})
    assert dotenv_values(cs.ENV_PATH)["SECRET"] == value


@pytest.mark.parametrize("value", ["a'b$c", "a\\b$c"])
def test_dollar_with_quote_or_backslash_is_rejected_clearly(value):
    with pytest.raises(cs.ConfigError, match="dollar"):
        cs.set_env({"X": value})


def test_newlines_are_rejected():
    with pytest.raises(cs.ConfigError):
        cs.set_env({"X": "a\nb"})


def test_comments_order_and_removal_are_preserved():
    cs.ENV_PATH.write_text("# keep me\nA=1\n\n# other\nB=2\n", encoding="utf-8")
    cs.set_env({"A": "10", "B": None, "C": "3"})
    text = cs.ENV_PATH.read_text(encoding="utf-8")
    assert text.startswith("# keep me\nA=10\n") and "B=" not in text and text.rstrip().endswith("C=3")


def test_clean_server_validation():
    ok = cs.clean_server({"host": "h", "user": "u"})
    assert ok["port"] == "22" and ok["label"] == "h"
    for bad in ({"host": "", "user": "u"}, {"host": "h", "user": ""}, {"host": "h", "user": "u", "port": "99999"},
                {"host": "h", "user": "u", "vmid": "abc"}):
        with pytest.raises(cs.ConfigError):
            cs.clean_server(bad)
