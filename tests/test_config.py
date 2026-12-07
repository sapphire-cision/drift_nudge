"""Config loading fails loudly and the shipped examples are valid."""
import json
from pathlib import Path

import pytest

from common import load_config
from session_check import validate_partner

ROOT = Path(__file__).resolve().parent.parent


def test_missing_config_points_to_example(tmp_path):
    with pytest.raises(SystemExit, match="copy drift_config.example.json to drift_config.json"):
        load_config(tmp_path / "drift_config.json")


def test_invalid_json_is_reported(tmp_path):
    p = tmp_path / "config.json"
    p.write_text("{not json")
    with pytest.raises(SystemExit, match="not valid JSON"):
        load_config(p)


@pytest.mark.parametrize("name", ["config.example.json", "drift_config.example.json"])
def test_examples_parse(name):
    assert isinstance(json.loads((ROOT / name).read_text()), dict)


def test_partner_placeholders_block_enabled_texting():
    partner = json.loads((ROOT / "config.example.json").read_text())["partner"]
    validate_partner(partner)              # disabled: placeholders are fine
    with pytest.raises(SystemExit, match="placeholders"):
        validate_partner(dict(partner, enabled=True))
    validate_partner(dict(partner, enabled=True, name="Sam", handle="sam-handle"))
