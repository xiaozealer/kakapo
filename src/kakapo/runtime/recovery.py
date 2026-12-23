"""Explain a failed operation without launching a job, installing a model or changing a user's selection."""

import math

from kakapo.runtime import protocol

# Public protocol data only. A plugin's message, arbitrary keys and traceback stay local.
_BOUNDS = ("most_s", "least_s", "max_s", "min_s", "max_chars", "max_speakers", "minimum", "maximum",
           "max_items", "min_items", "max_refs", "min_refs", "sample_rate")
_REASONS = {"too_long", "too_short", "silent", "unsupported_language", "out_of_range", "duration",
            "missing_input", "unsupported_format", "invalid_sample_rate"}


def problem(error):
    """Safe, typed evidence from either a whole worker failure or a failed batch item."""
    if not isinstance(error, protocol.WorkerError) or isinstance(error, protocol.Cancelled):
        return None
    code = error.code if isinstance(error.code, str) and error.code in protocol.ERRORS else protocol.FAILED
    data = error.data if isinstance(error.data, dict) else {}
    result = {"code": code}
    if isinstance(data.get("reason"), str) and data["reason"] in _REASONS:
        result["reason"] = data["reason"]
    limits = {k: v for k in _BOUNDS if type(v := data.get(k)) in (int, float)
              and -1e12 <= v <= 1e12 and math.isfinite(v)}
    if limits:
        result["limits"] = limits
    return result


def explain(problem, t):
    """Use the same host vocabulary on the user's card and in the agent's tool result."""
    code = problem["code"]
    text = {
        protocol.INVALID: t("The model rejected the inputs.", "模型拒绝了这些输入。"),
        protocol.UNSUPPORTED: t("The model does not support this request.", "模型不支持此请求。"),
        protocol.OUT_OF_MEMORY: t("The model ran out of memory.", "模型内存不足。"),
    }.get(code, t("The model could not complete this step.", "模型未能完成此步骤。"))
    units = {k: t(f"Maximum duration {v:g} s.", f"最长时长 {v:g} 秒。") if k in ("most_s", "max_s")
             else t(f"Minimum duration {v:g} s.", f"最短时长 {v:g} 秒。") if k in ("least_s", "min_s")
             else f"{k} = {v:g}" for k, v in problem.get("limits", {}).items()}
    return " ".join([text, *units.values()])


def suggestion(code, *, retries=0, alternative=None):
    if code == protocol.CANCELLED:
        return {"action": "stop", "model": None, "message": {"en": "Stopped.", "zh": "已停止。"}}
    if code == protocol.INVALID:
        return {"action": "ask_input", "model": None, "message": {"en": "Check the recording and requested settings before trying again.", "zh": "重试前请检查录音和参数。"}}
    if code == protocol.FAILED and not retries:
        return {"action": "offer_retry", "model": None, "message": {"en": "Review the completed steps. Retry only the failed part.", "zh": "请检查已完成的步骤，只重试失败的部分。"}}
    if code in (protocol.OUT_OF_MEMORY, protocol.UNSUPPORTED) and alternative:
        return {
            "action": "offer_fallback",
            "model": alternative.id,
            "message": {"en": f"Another installed local option is {alternative.name}. Review its settings before switching.", "zh": f"本机还可以使用{alternative.name}。切换前请确认设置。"},
        }
    return {"action": "explain", "model": None, "message": {"en": "No change was made to the selected model.", "zh": "没有更改所选模型。"}}
