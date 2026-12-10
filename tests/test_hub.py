"""`vexp new-bench --from hf:...` with the Hugging Face APIs faked (no network in tests)."""
import base64
import json
import urllib.parse

import pytest

from vexp import cli, config, hub
from vexp.scorers import mcq_letter

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
ROWS = [{"idx": i, "task": ["algebra", "geometry", "logic"][i % 3], "question": f"q{i}?",
         "choices": ["left", "right", "up"], "answer": f"({'ABC'[i % 3]})",
         "image": {"src": f"https://datasets-server.huggingface.co/cached-assets/x/{i}/image.jpg?sig=1"}}
        for i in range(250)]
FEATURES = [{"name": k, "type": {"_type": "Image"} if k == "image" else {"_type": "Value"}} for k in ROWS[0]]


def fake_get(url, token=None, raw=False, tries=4):
    u = urllib.parse.urlparse(url)
    q = dict(urllib.parse.parse_qsl(u.query))
    if raw:
        return PNG
    if u.path == "/splits":
        return {"splits": [{"config": "default", "split": "train"}, {"config": "default", "split": "test"}]}
    if u.path == "/rows":
        off, n = int(q["offset"]), int(q["length"])
        return {"features": FEATURES, "num_rows_total": len(ROWS),
                "rows": [{"row_idx": i, "row": json.loads(json.dumps(ROWS[i]))} for i in range(off, min(off + n, len(ROWS)))]}
    if u.path.startswith("/api/datasets/"):
        return {"sha": "abc123", "cardData": {"license": "mit"}}
    raise AssertionError(url)


def test_import_freeze_and_run(ws_dir, monkeypatch, capsys):
    monkeypatch.setattr(hub, "_get", fake_get)
    monkeypatch.setattr(hub, "PAUSE", 0)
    assert cli.main(["new-bench", "probe", "--from", "hf:org/probe-bench", "--sample", "120"]) == 0
    spec = (ws_dir / "benches" / "probe.toml").read_text()
    for line in ('id_key = "idx"', 'stratum_key = "task"', 'options_key = "choices"', 'image_key = "image"',
                 'scorer = "mcq_letter"', 'revision = "abc123"', 'split = "test"'):
        assert line in spec, line
    ws = config.load()
    rows = [json.loads(x) for x in (ws.site.storage / "datasets/probe/test.jsonl").read_text().splitlines()]
    assert len(rows) == 120 and rows[0]["image"].startswith("datasets/probe/images/")
    assert (ws.site.storage / rows[0]["image"]).read_bytes() == PNG
    assert cli.main(["freeze", "probe"]) == 0
    assert cli.main(["confirm", "-b", "probe", "--said", "ok (test)"]) == 0
    assert cli.main(["run", "-b", "probe", "-m", "mock-a", "-s", "quick"]) == 0
    assert "acc 0." in capsys.readouterr().out


def test_ambiguous_config_needs_a_choice(monkeypatch):
    monkeypatch.setattr(hub, "_get", lambda url, *a, **k: {"splits": [{"config": "2D", "split": "test"},
                                                                     {"config": "3D", "split": "test"}]})
    with pytest.raises(config.ConfigError, match="--config"):
        hub.pick_split("org/x", None, None, None)
    assert hub.pick_split("org/x", "3D", None, None) == ("3D", "test")


@pytest.mark.parametrize("gold", ["B", "(B)", "B.", 1, "right"])
def test_mcq_gold_forms(gold):
    sample = {"choices": ["left", "right", "up"], "answer": gold}
    spec = {"options_key": "choices"}
    assert mcq_letter("Answer: B", sample, spec)["correct"] == 1
    assert mcq_letter("Answer: C", sample, spec)["correct"] == 0


def test_rate_limit_retries_then_explains(monkeypatch):
    import io
    import urllib.error
    calls, sleeps = [], []

    def opener(req, timeout=60):
        calls.append(req.full_url)
        raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {"Retry-After": "7"}, io.BytesIO(b"<html>"))
    monkeypatch.setattr(hub.urllib.request, "urlopen", opener)
    monkeypatch.setattr(hub.time, "sleep", sleeps.append)
    with pytest.raises(config.ConfigError, match="rate-limiting"):
        hub._get("https://datasets-server.huggingface.co/splits?dataset=x")
    assert len(calls) == 6 and sleeps == [7.0] * 5
