"""vibe-experiment (`vexp`): vibe-experiment, don't vibe-engineer.

Fixed, stratified, nested sample ladders drawn from any public benchmark, so a researcher (or the
agents working for them) can find what a model gets wrong in minutes, then buy precision back by
moving up the ladder only when a finding is worth it.
"""
__version__ = "0.7.0"

from .registry import register_model_kind, register_pre_job, register_prepare, register_protocol, register_scorer, register_serving  # noqa: E402,F401
from . import scorers as _scorers  # noqa: E402,F401  (registers built-in scorers)
from . import models as _models  # noqa: E402,F401  (registers built-in model kinds)
from . import judge as _judge  # noqa: E402,F401  (registers the llm_judge scorer)
from . import vllm_serving as _vllm_serving  # noqa: E402,F401  (registers the built-in `vllm` serving backend)
