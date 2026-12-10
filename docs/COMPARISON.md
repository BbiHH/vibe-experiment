# vibe-experiment compared with other tools

## Evaluation harnesses

lm-evaluation-harness, lmms-eval, VLMEvalKit, OpenCompass, lighteval and Inspect AI are mature,
widely used, and the right place to produce reported numbers. vibe-experiment borrows from them (task specs
with prompt templates, separating inference from scoring, resumable runs, run logs with schemas)
and does not try to replace them.

| | Evaluation harnesses | vibe-experiment |
|---|---|---|
| Question | what does this model score on this benchmark? | where is this model wrong, and does my change fix it? |
| Unit of work | a task: dataset + one prompt protocol | an experiment: a hypothesis + controlled runs + a paired comparison |
| Samples | the full set (a `--limit` option for quick checks) | frozen, stratified, nested ladders + a disjoint holdout |
| Conditions | one protocol per task; variants are separate tasks | protocols are a first-class layer over the same frozen samples |
| Output | aggregate score tables | per-sample records, flips between runs, failure cases per stratum, CIs |
| Operator | a person at the command line | a person or an agent: one verb per operation, PASS / WARN / FAIL checks, written rules |
| Scope | breadth: hundreds of tasks | depth on the few benchmarks you are diagnosing |

Use them together: align vibe-experiment's prompt and scorer with the harness you will report from (cite the
file and commit in the bench spec), diagnose on the ladder, confirm on the full benchmark in the
harness.

## Benchmark-subset methods

Research on evaluating with fewer samples, for example tinyBenchmarks (IRT-selected subsets of
about 100 items per benchmark), anchor-point selection and metabench, shows that small subsets can
estimate full-benchmark scores well.

| | IRT / anchor-point subsets | vibe-experiment ladders |
|---|---|---|
| Goal | estimate the full-benchmark score from few items | diagnose failures quickly; estimate only with stated precision |
| Needs | many models' full results on the benchmark to fit the item model | dataset labels only |
| New benchmark | not until many models have been run on it | immediately |
| Scaling up | a fixed subset | nested budgets, every result reused on the next rung |
| Bias source | item selection depends on which models were in the fit | selection depends on no model |
| Statistical efficiency per item | higher | lower (stratified random) |

The two are complementary: a ladder rung could be replaced by an IRT subset where one exists. vibe-experiment
keeps the label-only design as the default so that it works on any benchmark, including one you
built yourself.

## Plain scripts

The common alternative is a small script per benchmark with a `head -n 100`. vibe-experiment replaces it with
frozen, stratified, comparable samples, a precision statement on every number, paired comparison,
and records that a colleague or an agent can pick up next week.
