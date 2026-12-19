import json

import pytest

from dexarm_pick_sort.storage import Macro, Settings, SettingsStore


def test_missing_file_returns_defaults(tmp_path):
    settings = SettingsStore(tmp_path / "settings.json").load()
    assert settings == Settings()
    assert settings.macros == []


def test_round_trip_preserves_macro_order_and_multiline_code(tmp_path):
    path = tmp_path / "nested" / "settings.json"
    original = Settings(
        macros=[
            Macro("first", "First", "line one\nline two\n"),
            Macro("second", "Second", "move(1, 2)"),
        ],
        device="/dev/ttyUSB0",
        baudrate=250000,
    )

    SettingsStore(path).save(original)

    assert SettingsStore(path).load() == original
    assert json.loads(path.read_text(encoding="utf-8"))["version"] == 1


@pytest.mark.parametrize(
    "content, message",
    [
        ("{", "Invalid settings JSON"),
        ('{"version":1,"version":1}', "duplicate field"),
        ('{"version":2,"device":"","baudrate":115200,"macros":[]}', "Unsupported settings version"),
        ('{"version":1,"device":"","baudrate":true,"macros":[]}', "baudrate"),
        ('{"version":1,"device":"","baudrate":115200,"macros":[{"id":"a","name":" ","code":"x"}]}', "name"),
        ('{"version":1,"device":"","baudrate":115200,"macros":[{"id":"a","name":"A","code":""}]}', "code"),
        ('{"version":1,"device":"","baudrate":115200,"macros":[{"id":"a","name":"A","code":"x"},{"id":"a","name":"B","code":"y"}]}', "duplicate macro id"),
        ('{"version":1,"device":"","baudrate":115200,"macros":[],"extra":0}', "unknown field"),
        ('{"version":1,"device":"","baudrate":115200,"macros":[{"id":"a","id":"b","name":"A","code":"x"}]}', "duplicate field"),
    ],
)
def test_invalid_file_raises_without_overwriting(tmp_path, content, message):
    path = tmp_path / "settings.json"
    path.write_text(content, encoding="utf-8")

    with pytest.raises(ValueError, match=message):
        SettingsStore(path).load()

    assert path.read_text(encoding="utf-8") == content


def test_save_replace_failure_keeps_existing_file(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    path.write_text('{"old":true}', encoding="utf-8")

    def fail_replace(source, destination):
        raise OSError("simulated replace failure")

    monkeypatch.setattr("dexarm_pick_sort.storage.os.replace", fail_replace)
    with pytest.raises(OSError, match="simulated replace failure"):
        SettingsStore(path).save(Settings())

    assert path.read_text(encoding="utf-8") == '{"old":true}'
    assert list(tmp_path.iterdir()) == [path]
