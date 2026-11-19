import json
import logging

import pytest

from backtestlab.log import configure_logging, get_logger


def test_json_logs(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO", "json")
    get_logger("bt", run_id="r1").info("run_started", bars=10)
    logging.getLogger("stdlib").warning("plain %s", "message")
    get_logger("bt").debug("hidden")
    lines = [json.loads(x) for x in capsys.readouterr().err.strip().splitlines()]
    assert lines[0]["event"] == "run_started"
    assert lines[0]["run_id"] == "r1"
    assert lines[0]["bars"] == 10
    assert lines[0]["level"] == "info"
    assert "timestamp" in lines[0]
    assert lines[1]["event"] == "plain message"
    assert len(lines) == 2
