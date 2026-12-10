import base64
import json

from vexp import benches, cli, config, models, runner

PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=")


def _vision_bench(ws_dir, n=40):
    data = ws_dir / "storage/datasets/vis"
    (data / "img").mkdir(parents=True)
    rows = []
    for i in range(n):
        (data / "img" / f"{i}.png").write_bytes(PNG_1PX)
        img = f"datasets/vis/img/{i}.png" if i % 2 else ["https://example.org/a.png", f"datasets/vis/img/{i}.png"]
        rows.append({"id": f"v{i}", "image": img, "question": "Which colour?", "options": ["red", "blue"],
                     "answer": "AB"[i % 2]})
    (data / "test.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (ws_dir / "benches/vis.toml").write_text(
        'data = "datasets/vis/test.jsonl"\nimage_key = "image"\nbalance_key = "answer"\n'
        'scorer = "mcq_letter"\n[protocols.direct]\nprompt = "{question}\\n{options}"\n')


def test_images_are_sent_inline(ws_dir, monkeypatch):
    _vision_bench(ws_dir)
    seen = []
    real = models.MODEL_KINDS["mock"]

    def capturing(spec):
        inner = real(spec)
        def call(prompt, extra):
            seen.append(extra.get("images"))
            return inner(prompt, extra)
        return call
    monkeypatch.setitem(models.MODEL_KINDS, "mock", capturing)
    assert cli.main(["freeze", "vis"]) == 0
    ws = config.load()
    out = runner.run(ws, "vis", "mock-a", "smoke", log=lambda *_: None)
    assert json.loads((out / "run.json").read_text())["metrics"]["n_error"] == 0
    assert seen and all(imgs for imgs in seen)
    flat = [u for imgs in seen for u in imgs]
    assert all(u.startswith(("data:image/png;base64,", "https://")) for u in flat)


def test_text_bench_has_no_images(ws_dir):
    ws = config.load()
    spec = benches.load_spec(ws, "toy")
    sample = benches.load_samples(ws, spec)[0]
    assert "images" not in benches.render(spec, "direct", sample, ws)[1]


def test_blind_control_protocol_withholds_images(ws_dir, monkeypatch):
    """The README's "is the model even looking at the image?" control."""
    _vision_bench(ws_dir)
    (ws_dir / "plugins/controls.py").write_text(
        'from vexp import register_protocol\n\n@register_protocol("no_image")\n'
        'def no_image(sample, prompt, spec):\n    return prompt, {"images": []}\n')
    bench = ws_dir / "benches/vis.toml"
    bench.write_text(bench.read_text() + '[protocols.blind]\nprompt = "{question}\\n{options}"\ntransform = "no_image"\n')
    seen = {}
    real = models.MODEL_KINDS["mock"]

    def capturing(spec):
        inner = real(spec)
        def call(prompt, extra):
            seen.setdefault(bool(extra.get("images")), 0)
            seen[bool(extra.get("images"))] += 1
            return inner(prompt, extra)
        return call
    monkeypatch.setitem(models.MODEL_KINDS, "mock", capturing)
    assert cli.main(["freeze", "vis"]) == 0
    assert cli.main(["run", "-b", "vis", "-m", "mock-a", "-p", "direct,blind", "-s", "smoke"]) == 0
    assert seen == {True: 4, False: 4}            # direct sees images, blind never does
