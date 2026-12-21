# AGENTS.md — developing vibe-experiment itself

This file is for agents changing the framework. Agents working in a user's workspace follow that
workspace's AGENTS.md (template: `vexp/templates/workspace/AGENTS.md`).

## Rules
1. Core is standard-library only (Python >= 3.11). Tests: `python -m pytest -q` must pass before and
   after every change.
2. One verb per routine operation. A new verb gets a `## \`verb\`` section in `docs/COMMANDS.md` in the
   same commit and an entry in `cli.VERBS` (`tests/test_commands_doc.py` enforces both).
3. Every comparison or check prints a verdict (PASS / WARN / FAIL, or a stated statistical verdict);
   never ask people to compare raw id lists.
4. No host names, user names or absolute user paths anywhere in the framework, templates or docs
   (`tests/test_privacy.py`). Examples use placeholders such as `/abs/path` and `my-gpu-box`.
5. Do not change a metric, the ladder algorithm or the run-identity hash silently: bump the algorithm
   name (e.g. `ladder_v3`), add a test, and note it in the changelog section of README.
6. Anything ported from external code (parsers, prompts, protocols) cites repo, file and commit in
   the docstring.
7. Changing the core agent-rules block in the template bumps `CORE_RULES_VERSION` in `scaffold.py`
   and the marker in the template together.
8. The framework is project-agnostic: no project's data, paths, bench names, hosts or decisions in
   code, templates or docs. Project-specific behaviour belongs in a workspace's `plugins/` and
   configs; the framework only offers the extension point.
9. Grow by modular increments: a new capability is one module or registry entry + its config key +
   a section in the docs + tests. Switched off (key absent), it changes no existing behaviour and no
   existing run id; if it must change either, rule 5 applies.
10. Anything extracted from a workspace project into the framework cites project, file and commit in
    the docstring, like rule 6, and drops every project-specific default on the way.
11. Settings that change results go through `confirm.py`: a new result-changing config key must be
    part of a bench or model fingerprint, so changing it requires the researcher's yes again.

## Map
- `vexp/config.py` sites, workspace, storage, write roots
- `vexp/splits.py` ladder algorithm; `vexp/manifests.py` freeze / verify / versions and `--extend`;
  `vexp/ladder.py` rung names, aliases, capped rungs, split resolution and rank-based gating
- `vexp/benches.py` bench specs, protocols, prompt rendering
- `vexp/models.py` model specs and built-in kinds; `vexp/scorers.py` built-in scorers
- `vexp/registry.py` plugin decorators and loader
- `vexp/runner.py` run, resume, metrics; `vexp/stats.py` CIs and McNemar
- `vexp/analysis.py` runs, table, cases, compare; `vexp/checks.py` run and workspace checks
- `vexp/index.py` derived sqlite index of the run records (`vexp index`, `vexp query`, source of `vexp table`)
- `vexp/records.py` experiment cards and index; `vexp/hub.py` Hugging Face import (stdlib HTTP)
- `vexp/assets.py` shared datasets / model weights: pinned Hub downloads into an add-only shared root (`vexp assets`)
- `vexp/confirm.py` researcher confirmations (fingerprints, modes, DECISIONS.md); `vexp/judge.py` LLM judge
- `vexp/jobqueue.py` job queue store, daemon, script jobs and control (`vexp queue`); `vexp/serving.py` serving groups, GPU split, in-flight slots;
  `vexp/vllm_serving.py` built-in `vllm` serving backend
- `vexp/remote.py` `--on <site>` ssh gateway; `vexp/scaffold.py` init, stubs, agent skill; `vexp/cli.py` verbs
- `vexp/templates/workspace/` what `vexp init` writes
