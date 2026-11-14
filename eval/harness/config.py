"""Paths and settings for the eval harness.

Project convention: env vars only, all optional. Model, effort and prompt
version come from ``backend.config`` through the task, so a run measures what
the pass ships.
"""

import argparse
import os
from pathlib import Path

from backend import config as backend_config
from backend.analysis.batched_analysis import BatchedSettings

EVAL_DIR = Path(os.environ.get("EVAL_DIR", "./data/eval"))

# The existing law ``--retrieved`` runs read: selection and texts frozen per
# document, shared by every run.
RETRIEVED_DIR = EVAL_DIR / "bestandsrecht"

# Batch manifests and diagrams of ``python -m eval.harness batches``, per setting.
BATCHES_DIR = EVAL_DIR / "batches"

# The Lektor pipeline a run uses: auto (the production rule), global or batched.
PIPELINE = os.environ.get("EVAL_PIPELINE", "auto").lower()

# auto's threshold over draft + Bempfs; set, batched analysis is on.
BATCHED_ABOVE = (int(os.environ["EVAL_BATCHED_ABOVE"])
                 if os.environ.get("EVAL_BATCHED_ABOVE") else None)

# Parallel calls; every one is a paid Claude call.
CONCURRENCY = int(os.environ.get("EVAL_CONCURRENCY", "10"))

# The Agent SDK's reasoning-effort levels.
EFFORTS = ["low", "medium", "high", "xhigh", "max"]


def batched_settings() -> BatchedSettings:
    """The batched pipeline's settings from the ``BATCH_*`` variables, as the
    pipeline configures them."""
    return BatchedSettings.from_config()


# Batch size, window and output cap a run directory's name leaves out.
BATCH_DEFAULTS = {"batch_chars": backend_config.DEFAULT_BATCH_CHARS,
                  "window_tokens": backend_config.DEFAULT_BATCH_WINDOW_TOKENS,
                  "max_output_tokens": backend_config.DEFAULT_BATCH_MAX_OUTPUT_TOKENS}


def batch_suffix(settings: BatchedSettings) -> str:
    """``-batch-<n>k-window-<n>k`` when batch size or window differ from
    ``BATCH_DEFAULTS``, ``-out-<n>k`` when the output cap does; else empty."""
    d = BATCH_DEFAULTS
    suffix = ""
    if (settings.batch_chars, settings.window_tokens) != (d["batch_chars"], d["window_tokens"]):
        suffix += (f"-batch-{settings.batch_chars // 1000}k"
                   f"-window-{settings.window_tokens // 1000}k")
    if settings.max_output_tokens != d["max_output_tokens"]:
        suffix += f"-out-{settings.max_output_tokens // 1000}k"
    return suffix


def default_tag(task, model: str, effort: str | None = None,
                max_turns: int | None = None, oracle: bool = False,
                committee: bool = False, retrieved: bool = False,
                max_input_chars: int | None = None, pipeline: str = "auto",
                batched_above: int | None = None,
                batched: BatchedSettings | None = None) -> str:
    """Prompt version, model, effort, turn limit, input set, input limit and
    pipeline: a run directory never mixes them.

    The task's own turn limit adds nothing to the name; neither does the draft
    alone, so its samples serve every context run on the same settings, nor the
    pipeline's input limit (``max_input_chars`` is given only when it differs),
    nor the ``auto`` pipeline. ``batched``, the batch settings of a run that may
    batch, adds ``batch_suffix``.
    """
    tag = f"{task.prompt_version}-{model}"
    if effort is not None:
        tag += f"-effort-{effort}"
    if max_turns not in (None, task.max_turns):
        tag += f"-turns-{max_turns}"
    if oracle:
        tag += "-oracle-bestandsrecht"
    if committee:
        tag += "-beschlussempfehlung"
    if retrieved:
        tag += "-abgerufen"
    if max_input_chars is not None:
        tag += f"-max-{max_input_chars // 1000}k"
    if pipeline != "auto":
        tag += f"-pipeline-{pipeline}"
    if batched_above is not None:
        tag += f"-batched-above-{batched_above // 1000}k"
    if batched is not None and pipeline != "global":
        tag += batch_suffix(batched)
    return tag


def add_pipeline_arguments(parser: argparse.ArgumentParser) -> None:
    """``--pipeline`` and ``--batched-above``, shared by ``run`` and ``report``."""
    parser.add_argument("--pipeline", choices=["auto", "global", "batched"],
                        default=PIPELINE,
                        help="the Lektor pipeline: auto follows the production rule, global "
                        "or batched force one (names the run directory unless auto; "
                        "EVAL_PIPELINE)")
    parser.add_argument("--batched-above", type=int, metavar="N", default=BATCHED_ABOVE,
                        help="auto batches documents over N characters (draft + "
                        "Beschlussempfehlungen); turns batched analysis on (names the run "
                        "directory; EVAL_BATCHED_ABOVE)")


def check_pipeline_arguments(parser: argparse.ArgumentParser, args) -> None:
    if args.task != "lektor" and (args.pipeline != "auto" or args.batched_above is not None):
        parser.error("--pipeline and --batched-above need --task lektor")
    if args.batched_above is not None and args.pipeline != "auto":
        parser.error("--batched-above needs --pipeline auto")


def pipeline_tag(task, args, batched: BatchedSettings) -> dict:
    """The run directory name's pipeline parts for ``default_tag``."""
    if task.pass_ != "lektor":
        return {}
    return {"pipeline": args.pipeline, "batched_above": args.batched_above, "batched": batched}


def run_dir(task: str, tag: str) -> Path:
    return EVAL_DIR / "runs" / f"{task}-{tag}"
