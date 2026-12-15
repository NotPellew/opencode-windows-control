"""The run-state file: contract shape, atomic writes, never a partial file for a reader."""

import json
import threading
import time

import pytest

from owc_voice.statefile import Mode, StateFile


@pytest.mark.parametrize("mode", list(Mode))
def test_file_has_the_contract_shape(tmp_path, mode):
    path = tmp_path / "state.json"
    before = int(time.time() * 1000)
    StateFile(path).write("ses_a", 7, mode)
    after = int(time.time() * 1000)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert set(data) == {"sessionID", "run", "mode", "updatedAt"}
    assert (data["sessionID"], data["run"], data["mode"]) == ("ses_a", 7, mode.value)
    assert isinstance(data["updatedAt"], int) and before <= data["updatedAt"] <= after


def test_modes_use_the_plugin_names():
    assert {m.value for m in Mode} == {"provisional", "final", "stopped"}


def test_the_parent_folder_is_created(tmp_path):
    path = tmp_path / "a" / "b" / "state.json"
    StateFile(path).write("ses_a", 1, Mode.FINAL)
    assert path.exists()


def test_a_later_write_replaces_the_earlier_one_and_leaves_no_temporary_file(tmp_path):
    path = tmp_path / "state.json"
    sf = StateFile(path)
    sf.write("ses_a", 1, Mode.PROVISIONAL)
    sf.write("ses_b", 2, Mode.STOPPED)
    assert sf.read()["sessionID"] == "ses_b"
    assert sf.read()["mode"] == "stopped"
    assert [p.name for p in tmp_path.iterdir()] == ["state.json"]


def test_the_writer_remembers_what_it_wrote(tmp_path):
    sf = StateFile(tmp_path / "state.json")
    sf.write("ses_a", 3, Mode.FINAL)
    assert (sf.session_id, sf.run, sf.mode) == ("ses_a", 3, Mode.FINAL)


@pytest.mark.parametrize("content", [None, "", "{not json", "\x00\x01"])
def test_read_returns_none_for_a_missing_or_broken_file(tmp_path, content):
    path = tmp_path / "state.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    assert StateFile(path).read() is None


def test_readers_never_see_a_partial_file_while_writers_replace_it(tmp_path):
    path = tmp_path / "state.json"
    writers = [StateFile(path), StateFile(path)]  # two instances: their locks do not exclude each other
    writers[0].write("ses_0", 0, Mode.FINAL)
    writes_each = 100
    stop = threading.Event()
    bad: list[str] = []
    reads = 0

    def reader() -> None:
        nonlocal reads
        while not stop.is_set():
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                continue  # the file is momentarily being replaced; a retry is the reader's job
            finally:
                time.sleep(0.001)  # the plugin polls; it does not spin
            reads += 1
            try:
                data = json.loads(text)
            except ValueError:
                bad.append(f"not JSON: {text[:60]!r}")
                continue
            if set(data) != {"sessionID", "run", "mode", "updatedAt"} or data["sessionID"] != f"ses_{data['run'] % 3}":
                bad.append(f"torn or wrong content: {data}")

    def writer(sf: StateFile, offset: int) -> None:
        for i in range(writes_each):
            run = offset + 2 * i
            try:
                sf.write(f"ses_{run % 3}", run, Mode.FINAL)
            except Exception as e:
                bad.append(f"write failed: {e!r}")

    read_thread = threading.Thread(target=reader)
    read_thread.start()
    write_threads = [threading.Thread(target=writer, args=(sf, n)) for n, sf in enumerate(writers)]
    for t in write_threads:
        t.start()
    for t in write_threads:
        t.join(timeout=30)
    stop.set()
    read_thread.join(timeout=5)
    assert not any(t.is_alive() for t in write_threads), "a writer got stuck"
    assert bad == []
    assert reads > 0
    assert [p.name for p in tmp_path.iterdir()] == ["state.json"]
