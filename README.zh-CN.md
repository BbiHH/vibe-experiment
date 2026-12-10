<div align="center">

<img src="docs/assets/vexp-logo.png" width="120" alt="vexp logo">

# vibe-experiment

### 让 Agent 做实验，别让它做工程。

**你问了 Agent 一个 5 分钟的问题，它给你搭了一条评测流水线。**

vexp 是 Claude Code、Codex、Gemini CLI 的外挂插件，让 LLM 和多模态大模型实验<br>
保持小、可复用、几分钟出结论，而且 bench 和指标都由你自己定。<br>
**按自己的研究需要，组建一套自己的 personal bench，用它快速验证每一个想法。**

![python](https://img.shields.io/badge/python-3.11%2B-blue)
![dependencies](https://img.shields.io/badge/dependencies-0-brightgreen)
![license](https://img.shields.io/badge/license-MIT-green)
![agents](https://img.shields.io/badge/agents-Claude%20Code%20%7C%20Codex%20%7C%20Gemini%20CLI-8A2BE2)
![models](https://img.shields.io/badge/models-LLM%20%7C%20MLLM-orange)

[这是什么](#-这是什么) · [是不是很眼熟](#-是不是很眼熟) · [你能得到什么](#-你能得到什么) · [整体结构](#-整体结构) · [快速上手](#-快速上手) · [自己的 bench](#-自己的-bench自己的指标) · [直接问](#-直接问) · [常见问题](#-常见问题) · [English](README.md)

</div>

<p align="center">
<img src="docs/assets/readme-cover.jpg" width="900" alt="vexp：Claude Code、Codex、Gemini CLI 的评测插件"><br>
<sub>封面为示意图，图中命令是简化写法。真实命令和真实输出见<a href="#-快速上手">快速上手</a>。</sub>
</p>

## 📖 这是什么？

**给谁用。** 所有要评测 LLM 或多模态大模型的人：做研究的、训练或微调模型的、调 prompt 的，并且希望让编程 Agent 来跑腿。

**要解决的问题。** 模型研究的日常，大多是一串小问题：新 checkpoint 更好吗？微调把数学搞坏了吗？模型真的在看图吗？每个问题本该几分钟就有答案。可一交给编程 Agent，它就当成一个软件工程来做：新写数据加载、新写 prompt、新写答案解析，然后跑完整个 benchmark 或随手抽 50 条，最后给你两个和昨天没法比的准确率。你花了几个小时和不少额度，换来一个不敢信的数字。

**vexp 做什么。** 把 Agent 缺的研究习惯交给它，分三部分：

1. **一个 skill**，给 Agent 读：先跑小的，在同一批样本上配对比较，给出结论，改动任何影响结果的东西前先问你。
2. **一个有 25 个动词的命令行**，每一步都是一条命令（`freeze`、`run`、`compare`……），不用新写代码。
3. **一套 workspace 结构**：benchmark、模型、冻结的样本 id 和实验记录，放在你自己的一个小 git 仓库里。

**你自己的 personal bench。** 公开榜单很少正好在问你关心的问题。用 vexp，你可以按自己的研究需要组建一套 bench：挑出和你相关的公开 benchmark，加上你自己的 probe 集（一个 JSONL 文件，放你关心的那些例子），选一个现成的指标或自己写一个，再写清楚每个 bench 怎么评。冻结一次之后，每个新想法、新 prompt、新 checkpoint 都是在同一批样本上的一次快速配对测试，和你以前跑过的所有结果都能直接比较。

**你得到什么。** 几分钟内，在 32–128 条冻结的、有代表性的样本上给出答案，并告诉你差异是真的还是噪声；同时留下记录，你、合作者或另一个 Agent 之后都能接着做。

<details>
<summary><b>给 Agent 看：同样的内容，写成事实</b></summary>

```text
name         vibe-experiment; CLI and Python package: vexp; Python >= 3.11, no dependencies
purpose      small, repeatable, paired experiments on LLMs / MLLMs, run by a coding agent
use when     the user asks a quick empirical question about a model, checkpoint, prompt,
             condition or answer parser ("is B better than A?", "where does it fail?")
not for      official benchmark numbers for a paper: use lm-eval, VLMEvalKit, OpenCompass
bench        a JSONL file + benches/<name>.toml (prompt protocols, scorer, stratum keys)
model        models/<name>.toml pointing at any OpenAI-compatible endpoint
sample sets  frozen, nested: smoke (4) ⊂ quick (32) ⊂ standard (64) ⊂ validation (128), + holdout
loop         freeze -> run -> check -> compare -> cases -> card / log
outputs      PASS / WARN / FAIL checks; "clear difference" / "likely difference" /
             "not distinguishable at this budget"; experiment cards in experiments/
reuse        model outputs are cached; changing a scorer re-scores with zero model calls
ask first    new benches, prompts or model settings; validation, holdout or full runs
read next    `vexp skill` (the full rules), then the workspace's AGENTS.md
```
</details>

## 😩 是不是很眼熟？

| 😩 现在的 Agent | 😎 装上 vexp 的 Agent |
|---|---|
| 把一个快速的问题做成一个工程 | 几步就给出答案 |
| 额度烧在管道工程上 | 额度花在你的问题上 |
| 每个想法都跑完整个 benchmark | 先跑小的，值得时才加大 |
| 报一个你不敢信的数字 | 告诉你差异是不是真的 |
| 每次运行都悄悄换了标准 | 每个实验都固定、可比 |
| 把管道故障当成模型的问题 | 把基础设施的问题和模型的失败分开 |
| 每改一点就重新付一次钱 | 已有的答案全部复用 |
| 第二天全忘了 | 从上个会话停下的地方接着做 |
| 数据、评测代码、结果散落各处 | 都放在一个归你所有的地方 |

## ✨ 你能得到什么

- 🧠 **把你的意图交给 Agent。** 让 Claude Code、Codex、Gemini CLI 像研究者一样做实验，而不是像工程师一样造软件。
- 🪜 **先跑小的。** 冻结的、有代表性的样本集；大部分想法在最小的一档就有结论。
- ♻️ **什么都不付两次钱。** 答案在不同运行、不同样本量、不同指标之间复用。
- 🧰 **自己的 bench，自己的指标。** 任何数据、任何打分规则，不用搭流水线。
- 📥 **公开 benchmark 一步导入。** 直接从 Hugging Face 导入。
- ⚖️ **给结论，不只给数字。** 每次比较都告诉你差异是不是真的。
- 🛡️ **默认诚实。** 固定的样本、固定的设置、可信的失败。
- 📝 **实验自己写好记录。** 任何 Agent 或合作者都能接着做。
- 🖥️ **从笔记本到 GPU 服务器。** 同一套流程，本地远程都一样。
- 🖼️ **LLM 和多模态大模型都支持。** 任何 OpenAI 兼容接口。
- 🪶 **零依赖。** 你自己仓库里的普通文件。

## 🧱 整体结构

```
              你  ──►  你的编程 Agent  (Claude Code · Codex · Gemini CLI)
                                │
                                │  vexp skill：怎样做一个快速、诚实的实验
                                ▼
            ┌─────────────────────── vexp（框架）───────────────────────┐
            │  样本分档 · runner · 答案复用 · 结论 · 实验记录           │
            └───────────────┬───────────────────────────┬───────────────┘
                            ▼                           ▼
              工作区（你的 git 仓库）             存储（每台机器各一份）
              bench · 模型 · 指标                 数据集 · 图片
              冻结的样本 · 实验记录               每一条模型答案
```

- **框架**：通用，所有人都一样；它对你的项目一无所知。
- **工作区**：和你的研究有关的一切（benchmark、模型、prompt、你自己的指标和方法、实验记录），放在一个归你所有的小 git 仓库里。
- **存储**：大文件，放在跑模型的那台机器上：笔记本、GPU 服务器或共享盘。

升级 vexp 不用动你的项目；换到 GPU 服务器上，流程也不用变。

## ⚡ 快速上手

三条命令，不需要 GPU，也不需要 API key：

```bash
pip install git+https://github.com/BbiHH/vibe-experiment
vexp init my-lab --example && cd my-lab     # 一个带 toy bench 和两个 mock 模型的工作区
vexp skill --install                        # 教会 Claude Code、Codex 和 Gemini CLI 怎么用它
```

然后在你的 Agent 里打开 `my-lab`，用大白话问：

> **你：** 在 toy bench 上，mock-b 比 mock-a 强吗？

Agent 会跑几条命令（`freeze`、先 `run` 32 题再加 32 题、`compare`），然后给你看这个，这是 toy 示例的真实输出：

```
| | B right | B wrong |
|---|---|---|
| A right | 33 | 5 (lost) |
| A wrong | 22 (gained) | 4 |

acc A 59.4%  ->  acc B 85.9%   (Δ +26.6 pts)
exact McNemar p = 0.00151  ->  clear difference
```

不是"*85.9 对 59.4*"，而是**哪些题翻转了、差异是不是真的**。

**接你自己的 benchmark 和模型？** 也是直接说：

> **你：** 从 Hugging Face 导入 MMLU-Pro，再加上我们部署在 localhost:8000 的 Qwen2.5-7B。

```
Agent:  vexp new-bench mmlu-pro --from hf:TIGER-Lab/MMLU-Pro --sample 500
        [vexp] importing TIGER-Lab/MMLU-Pro (config default, split test)
        imported 500 rows (0 images) to .../storage/datasets/mmlu-pro/test.jsonl
        wrote benches/mmlu-pro.toml with guesses: id_key=question_id, stratum_key=category,
              options_key=options, answer_key=answer, scorer=mcq_letter, balance_key=answer
        vexp new-model Qwen/Qwen2.5-7B-Instruct

        冻结之前确认一下：prompt 是"{question} / Options / 只回答选项字母"，按选项字母打分，
        按 category（14 个学科）分层。可以吗？
```

Agent 会把影响结果的设置拿给你看，你同意后再冻结分档。几分钟，只做一次。vexp 对接任何 OpenAI 兼容接口，所以先用 vLLM 或 SGLang 把模型起起来（或者直接用 API）。

<details>
<summary>这两个文件长什么样</summary>

```toml
# models/qwen2.5-7b-instruct.toml   （任何 OpenAI 兼容接口：vLLM、SGLang、LMDeploy、各类 API）
kind = "openai"
base_url = "http://localhost:8000/v1"
model = "Qwen/Qwen2.5-7B-Instruct"
api_key_env = "MY_API_KEY"            # 只写环境变量的名字，key 永远不进文件
temperature = 0.0
```

```toml
# benches/mybench.toml
data = "datasets/mybench/test.jsonl"  # 放在存储目录下，哪台机器跑就放哪台
stratum_key = "category"              # 每一档保持类别比例
group_key = "image_id"                # 同一张图的题不拆到不同分档
balance_key = "answer"                # 保持标准答案选项的比例（选择题）
image_key = "image"                   # 多模态：图像路径或 URL（可以是列表）；纯文本就不写
scorer = "mcq_letter"                 # mcq_letter | mmmu_mcq | anls | llm_judge | ... | 你的插件

[protocols.direct]
prompt = "{question}\n{options}\nAnswer with the option's letter."

[protocols.cot]
prompt = "{question}\n{options}\nThink step by step, then end with \"Answer: <letter>\"."
```

</details>

### 加到你自己的项目里

**这个仓库是 vexp 的源代码，平时不用在这里面工作。**vexp 是你的 Agent 在*你自己的项目*里使用的工具，就像它用 pytest 或 git 一样。在 Claude Code、Codex 或 Gemini CLI 里打开你的项目，粘贴这段话：

> 在这个项目里接入 vexp，不要破坏任何东西。先用
> `pip install git+https://github.com/BbiHH/vibe-experiment` 安装，运行 `vexp skill --install --dir .`，
> 然后读 `vexp skill`，按其中"已有项目"的 setup 流程来做。写任何文件之前，先给我看
> `vexp init . --dry-run` 会加什么。保留所有已有文件，复用我们已有的数据、冻结样本和评测代码，不要重新造。

之后 Agent 会带着你一步步完成，凡是影响结果的地方都会先问你：

1. 在一个新的 git 分支上，先给你看 dry-run 列表，等你同意后再运行 `vexp init .`。
2. 让 vexp 指向你已有的东西：数据目录作为 storage，JSONL 作为 bench 数据，已经冻结的样本原样接管（不重新抽样），你的 prompt 和评分代码用插件包一层直接调用。
3. 问你实验怎么做（解码设置、基线、预算、什么算结论），把你的回答作为项目规则写进 `AGENTS.md`，然后跑一次 smoke 和 `vexp doctor`。

**哪些东西不会被动。**`vexp init` 不会覆盖任何文件：已有的 `AGENTS.md` 会在最前面加上 vexp 的核心规则，你原来的内容保留为项目规则（比核心规则更严格的，以你的为准）；`.gitignore`、`CLAUDE.md`、`GEMINI.md` 只加一两行。你的文件不会被移动、改名、删除或改写，Agent 只提交它新加的文件。

| 什么 | 放在哪 |
|---|---|
| vexp 这个工具 | 用 pip 安装（这个仓库是它的源码） |
| 你的 bench、模型配置、冻结样本、实验记录、`plugins/` | 你项目自己的 git 仓库 |
| 数据集、图片、模型输出 | 每台机器上的 storage（`vexp.toml` 里的 `[sites.*]`） |

接下来就像上面的 toy 例子那样，直接问 Agent 关于你模型的问题。要用 GPU 服务器，只需再加一个 `[sites.gpu]`，让 Agent 帮你加就行。也可以让它在项目里固定 vexp 的版本（例如写进 `requirements.txt`），让每台机器、每个合作者用的都是同一版。只有你的项目才需要的代码留在项目的 `plugins/` 里；所有项目都用得上的功能，欢迎在这里提 PR。

## 💡 为什么有效

编程 Agent 很擅长软件工程，而问题恰恰出在这里：给它一个科研问题，它就去造软件。它缺的，是你心里想了、却没说出口的那些话：

| 你说*"快速看一下新 checkpoint 是不是更好"*，其实还想说…… | Agent 实际做的是 |
|---|---|
| 先拿几十道有代表性的题看看就够了 | 全量跑，或者随手抽 50 道 |
| 用和上次一样的题，结果才对得上 | 每个会话重新抽题 |
| 复用我们已经有的数据、prompt 和解析器 | 重新写一套 |
| 已经有的答案别再花钱跑一遍 | 全部重跑 |
| 配对比较，告诉我差异是不是真的 | 报两个准确率 |
| 记下来，明天接着做 | 第二天全忘了 |

**vexp 把你没说出口的意图交给 Agent。** 它是一个外挂插件，不是又一个要学的新工具：一个 skill、一个小命令行和一套工作区约定，把科研实验里的软件工程剥掉，只留下科研本身。同样的算力，也因此有了完全不同的花法：

<p align="center">
<img src="docs/assets/hero.zh-CN.svg" width="820" alt="一次全量评测的算力，可以做 90 次快速实验">
</p>

<p align="center"><b>一次全量评测的算力，检验 90 个想法。</b></p>

### vexp 不是什么

- **不是新的评测框架。** 它不替代 lm-eval、VLMEvalKit 或 OpenCompass。论文里的数字请用它们；vexp 是在那之前、每天都在做的快速检验。
- **不是笼子。** 它不限制模型或 Agent 的能力。科研需要写代码时（新的实验条件、解析器、模型封装），Agent 照样写，写成工作区里的插件，vexp 像运行其他东西一样运行它。
- **不是平台。** 没有服务器、没有数据库、不用注册：一个零依赖的 pip 包，加上你自己 git 仓库里的普通文件。

## 🧰 自己的 bench，自己的指标

公开 benchmark 很少正好在问你关心的问题。在 vexp 里，**你自己的 benchmark 就是一个 JSONL 文件，你自己的指标就是一个 Python 函数。** 其余的一切（冻结的分档、runner、输出复用、配对结论、实验卡片）都是现成的。Agent 只需写十几行，而不是一整条评测流水线，token 也都花在你的问题上。

**例子：我们的模型真的遵守"只回复 JSON"吗？**

```jsonl
{"id": "j1", "category": "nested", "question": "Give the user's name and age as JSON: Ana is 31.", "keys": ["name", "age"]}
```

```toml
# benches/json-probe.toml
data = "datasets/json-probe/data.jsonl"   # 上面的 JSONL，放在存储目录下
stratum_key = "category"
answer_key = "keys"
scorer = "json_has_keys"

[protocols.direct]
prompt = "{question}\nReply with JSON only."
```

```python
# plugins/json_metrics.py
import json, re
from vexp import register_scorer

def _obj(response):
    m = re.search(r"\{.*\}", response, re.S)
    try:
        return json.loads(m.group(0)) if m else None
    except ValueError:
        return None

@register_scorer("json_has_keys")
def json_has_keys(response, sample, spec):
    obj = _obj(response)
    if not isinstance(obj, dict):
        return {"parsed": None, "parse_status": "unparsed", "correct": 0}
    return {"parsed": sorted(obj), "parse_status": "ok", "correct": int(set(sample["keys"]) <= set(obj))}
```

```bash
vexp preview json-probe                     # 看渲染出的 prompt；评分器自检要通过
vexp confirm -b json-probe -m my-model --show   # 会改变结果的设置，给你确认
vexp confirm -b json-probe -m my-model --said "没问题，跑吧"
vexp freeze json-probe
vexp run -b json-probe -m my-model -s quick
```

第二天你觉得多出来的键也该算错？加一个 `json_exact_keys` 打分器，把 TOML 里的 `scorer` 换掉，再跑一遍同样的命令：已有的每条输出都会重新打分，**一次模型都不调用**。新增一个指标，只花你一个函数，而不是重跑一遍。

这里的指标可以是任何"逐题判对错"的规则：正则、JSON 是否合法、长度限制、工具调用格式、对生成代码跑单元测试、调用你自己的检查器。输入可以是文本也可以是图片；提示、裁剪、system prompt 等实验条件，则写成同一批冻结题上的 protocol。

<sub>这个例子原样跑在测试里：`tests/test_own_bench.py`。</sub>

## 💬 直接问

下面每一个都只是对 Agent 说的一句话。展开看它替你跑了什么。

<details open>
<summary><b>"新 checkpoint 是真的更好，还是噪声？"</b></summary>

```
Agent:  vexp run -b mmlu-pro -m ckpt-old,ckpt-new -s quick
        vexp compare mmlu-pro-direct-ckpt-old-quick mmlu-pro-direct-ckpt-new-quick
          -> +6.2 个点（翻对 4 题，翻错 2 题），在这个样本量下分不出来（往上升一档）
        vexp run -b mmlu-pro -m ckpt-old,ckpt-new -s standard   # 只跑新增的 32 题
        vexp compare mmlu-pro-direct-ckpt-old-standard mmlu-pro-direct-ckpt-new-standard
          -> +12.5 个点（翻对 9 题，翻错 1 题），McNemar p = 0.021，很可能有差异
        vexp table --bench mmlu-pro --by-stratum

结论:    新 checkpoint 很可能更好（64 道配对题上 +12.5 个点）。
在哪:    9 道翻对的题里有 7 道是数学和物理；法律和历史没有变化。
下一步:  要在 holdout 上确认一次吗？（需要你同意）
```
<sub>示意会话；命令和结论格式是真实的。</sub>
</details>

<details>
<summary><b>"微调有没有把什么搞坏？"</b></summary>

```bash
vexp run -b mmlu-pro,gsm8k,mmmu -m base,finetuned -s quick   # 一条命令横扫多个 benchmark
vexp table --split quick                                     # 每个准确率都带 95% 置信区间
vexp compare gsm8k-direct-base-quick gsm8k-direct-finetuned-quick
```
</details>

<details>
<summary><b>"到底错在哪？是模型的问题还是解析器的问题？"</b></summary>

```bash
vexp table --bench mmlu-pro --by-stratum
vexp cases mmlu-pro-direct-my-model-standard unparsed        # 先查解析器
vexp cases mmlu-pro-direct-my-model-standard wrong --stratum math -n 10
# 解析器太严？改 benches/mmlu-pro.toml 里的 scorer，然后：
vexp run -b mmlu-pro -m my-model -s standard                 # 重新打分，不调用模型
```
</details>

<details>
<summary><b>"模型到底有没有在看图？"（多模态的基本检查）</b></summary>

经典的对照实验：把图拿掉，问同样的问题。如果准确率几乎不降，说明模型是在靠文本先验答题。这个实验条件在你的工作区里只要三行：

```python
# plugins/controls.py
from vexp import register_protocol

@register_protocol("no_image")
def no_image(sample, prompt, spec):
    return prompt, {"images": []}        # 同样的 prompt，不给图
```

```toml
# benches/mmmu.toml：同一批冻结题上多加一个条件
[protocols.blind]
prompt = "{question}\n{options}\nAnswer with the option's letter."
transform = "no_image"
```

```bash
vexp run -b mmmu -m my-vlm -p direct,blind -s standard
vexp compare mmmu-direct-my-vlm-standard mmmu-blind-my-vlm-standard
```
</details>

<details>
<summary><b>"我睡觉的时候，让它在 GPU 服务器上跑。"</b></summary>

```bash
vexp --on gpu --detach run -b mmlu-pro,mmmu -m my-model -s validation   # 在服务器的 tmux 里跑，带日志
vexp --on gpu wait <session>                                           # 退出码 3 = 还在跑
vexp fetch gpu <run-id>                                                # 取回结果，用 table / compare 看
```
</details>

<details>
<summary><b>"把这个整理成实验记录，再接着 Codex 昨天的进度往下做。"</b></summary>

```bash
vexp card "新 checkpoint 更好吗？" mmlu-pro-direct-ckpt-old-standard mmlu-pro-direct-ckpt-new-standard
# -> experiments/EXP-012-新-checkpoint-更好吗.md：运行、配对结论、各类别变化
#    并在 experiments/INDEX.md 里加一行
vexp log mmlu-pro-direct-ckpt-new-standard --append   # RUNLOG.md：命令、commit、准确率、检查结果
vexp doctor                                           # site、数据、manifest、模型、规则：PASS / WARN / FAIL
```

所有 Agent 读的是同一份 `AGENTS.md`、`RUNLOG.md`、`HANDOFF.md` 和 `experiments/INDEX.md`，所以 Claude、Codex、Gemini 和下周的你，都从同一个地方接着做。
</details>

更喜欢自己敲？上面每一个都可以手动执行：[docs/COMMANDS.md](docs/COMMANDS.md)。

## 🤖 skill 教会了 Agent 什么

- **先跑小的。** 用 `smoke` 检查流程，用 `quick` 回答问题，只有结论是"*分不出来*"时才升档。模型输出会被复用，升一档只为新增的题付费。
- **看结论，不看日志。** 它读的是 `clear difference` / `likely difference` / `not distinguishable at this budget` 和 PASS / WARN / FAIL 检查，而不是一大段日志。
- **先查解析器，再怪模型。** 它会先看解析失败的答案。
- **先框定，再动手。** “试试短一点的 prompt”会先变成一个问题、一组配对比较、一个 bench 和一条判定规则，用几行给你看过再跑，Agent 不容易跑偏。
- **项目规则集中放在一处。** “一律 temperature 0”“对照组固定用 base-7b”“API 调用超过 2000 次先问我”：说一次，Agent 把这一行给你看，你同意后写进工作区的 `AGENTS.md`，之后每个 Agent 跑实验前都对照它检查。
- **会改变结果的事由你决定，而且命令强制执行。** 新 benchmark、prompt、评分器、判分模型、样本量和模型设置，要等 `vexp confirm` 用你的原话记下同意后才能跑（`tty` 模式下只有你本人在终端里能确认）；日常运行不再重复问。
- **默认诚实。** 冻结样本、配对比较、holdout 只用一次、不为了让实验组赢而反复改 prompt。
- **五行汇报**，然后写实验卡片和日志，下个会话从这里接着做。

自己读一遍：`vexp skill`。完整规则见 [docs/AGENT_PROTOCOL.md](docs/AGENT_PROTOCOL.md)。

## 🎯 32 道题的结论，为什么值得信？

随手 `--limit 100` 什么也证明不了。vexp 的小样本集是专门设计过的：

- **有代表性**：每一档都保持类别比例（以及答案选项的比例）；同一张图或同一段文字的题不会被拆开。
- **冻结**：样本 ID 提交到 git，今天和下周、你和合作者，比较的永远是同一批题。
- **诚实**：每个准确率都带 95% 置信区间；配对比较在分不出来时会直接说"*not distinguishable*"。
- **嵌套，外加 holdout**：升一档只为新增的题付费；一份不重叠的 holdout 用来最后确认一次。

| 分档 | 题数 | 准确率 95% 置信区间 | 配对比较能达到 p<0.05 的最小差异 |
|---|---|---|---|
| quick | 32 | ±17.3 个点 | 18.8 个点 |
| standard | 64 | ±12.2 个点 | 9.4 个点 |
| validation | 128 | ±8.7 个点 | 4.7 个点 |

## ⚖️ 和其他工具的比较

| | 评测框架<br><sub>lm-eval、lmms-eval、VLMEvalKit、OpenCompass</sub> | notebook | Agent 自己写脚本 | **vexp** |
|---|:-:|:-:|:-:|:-:|
| 几分钟配好一个新实验 | ❌ | ✅ | ❌ | ✅ |
| 几分钟出结果 | ❌ | ✅ | ❌ | ✅ |
| 小样本结果可信 | ❌ | ❌ | ❌ | ✅ |
| 下周还能对比 | ✅ | ❌ | ❌ | ✅ |
| Agent 驱动起来便宜 | ❌ | ❌ | ❌ | ✅ |
| 论文用的官方数字 | ✅ | ❌ | ❌ | ❌ 请用评测框架 |

vexp 是正式评测之前的日常循环，不替代评测框架。

## ❓ 常见问题

<details>
<summary><b>32 道题是不是太少了？</b></summary>

如果是要精确估计 benchmark 分数，确实太少，vexp 在每个数字上都会给出置信区间。但做诊断往往够用：改坏了、解析器有 bug、效应很大，这些在 32 题上就能看出来；而且模型在某道题上答错，样本量多大都是事实。结论是"分不出来"时，往上升一档，只为新增的题付费。
</details>

<details>
<summary><b>一定要用编程 Agent 吗？</b></summary>

不用。每个命令都可以手动敲。这些设计让 Agent 驱动起来很省，但人用起来同样快。
</details>

<details>
<summary><b>skill 支持哪些 Agent？</b></summary>

Claude Code（`~/.claude/skills`），以及 Codex 和 Gemini CLI（`~/.agents/skills`）。用 `--dir .` 只装到当前项目。其他 Agent 可以直接读 `vexp skill` 的输出或工作区里的 `AGENTS.md`。
</details>

<details>
<summary><b>能给哪些类型的答案打分？</b></summary>

内置选择题（`mcq_letter`：标准答案可以是字母、`(C)`、下标或选项原文）、精确匹配和数值题，另有 MMLU-Pro、MMMU、MathVista 的官方解析器、文档问答用的 ANLS，以及给开放式回答用的 LLM judge（`scorer = "llm_judge"`，判分结果会缓存）。其他类型写一个几行的打分插件就行。
</details>

<details>
<summary><b>支持多模态模型吗？</b></summary>

支持。在 bench 配置里设置 `image_key`：本地图片内联发送，URL 直接透传，可以接任何 OpenAI 兼容接口。裁剪、遮挡等视觉条件写成 protocol 插件。
</details>

<details>
<summary><b>和 tinyBenchmarks 这类子集方法有什么区别？</b></summary>

那些方法用很多模型的历史结果来挑题，目的是估计完整分数。vexp 只用数据集自带的标签，所以对昨天刚发布的 benchmark、或者你自己做的数据集都能直接用；它的目标是诊断和配对比较。详见 [docs/COMPARISON.md](docs/COMPARISON.md)。
</details>

<details>
<summary><b>我的数据会去哪里？</b></summary>

哪儿也不去。数据集、模型权重和运行结果都留在你自己的机器上；工作区仓库只保存配置、样本 ID 和日志。vexp 不保存任何 benchmark 数据。
</details>

## 🗺️ 路线图

**v0.1 是早期版本，公开迭代。** 现在已经可用且有测试的：Hugging Face 导入、冻结 → 运行 → 检查 → 比较 → 看错题 → 实验卡片 / 日志、模型输出复用和免费重新打分、文本和图像输入、插件、远程 site、Agent skill。接下来的重点是让配置时间再短一些：

- [x] 面向 Claude Code、Codex 和 Gemini CLI 的 Agent skill（`vexp skill --install`）
- [x] 一条命令导入 Hugging Face 上的 benchmark（`vexp new-bench x --from hf:org/ds`）
- [x] 实验卡片和实验索引（`vexp card`）
- [x] 改解析器不用重新调用模型
- [ ] 可分享的 bench 配方：别人已经配好了 MMMU，你就不用再配
- [ ] 所有命令支持 `--json` 和安静模式
- [ ] **个人 probe 集**：你自己的 prompt，从你发现的错题里不断积累
- [x] LLM judge 打分（判分结果缓存），MMLU-Pro / MMMU / MathVista / ANLS 官方解析器
- [ ] 在 GPU 预算内启停模型服务
- [ ] 一份实测对比：同一个 Agent 用和不用 vexp，各消耗多少 token、多少时间、结论对不对

详见 [docs/ROADMAP.md](docs/ROADMAP.md)。

<div align="center">

**如果 vexp 帮你省下了一次全量评测，点个 ⭐，再推荐给实验室的同学。**

非常欢迎提想法、issue 和 PR。

</div>

---

<sub>

**文档：** [方法论](docs/METHODOLOGY.md) · [Agent 协议](docs/AGENT_PROTOCOL.md) · [架构](docs/ARCHITECTURE.md) · [命令](docs/COMMANDS.md) · [接入 bench](docs/ADDING_A_BENCH.md) · [比较](docs/COMPARISON.md) · [路线图](docs/ROADMAP.md)

**许可证：** MIT。各 benchmark 保留各自的许可证；vibe-experiment 只保存样本 ID 和你的配置，不保存 benchmark 数据。

</sub>
