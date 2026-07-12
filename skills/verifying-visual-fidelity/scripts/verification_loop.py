#!/usr/bin/env python3
from __future__ import annotations

import math


MATERIAL_IMPROVEMENT = 0.01


def should_stop(history: list[dict], max_iterations: int, threshold: float) -> dict:
    """Return the first applicable terminal condition for a verification history."""
    if isinstance(max_iterations, bool) or not isinstance(max_iterations, int) or max_iterations < 0:
        raise ValueError("max_iterations must be a non-negative integer")
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not math.isfinite(threshold) or not 0 <= threshold <= 1:
        raise ValueError("threshold must be finite and between 0 and 1")
    for item in history:
        score = item.get("score", 0.0)
        if isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(score) or not 0 <= score <= 1:
            raise ValueError("every score must be finite and between 0 and 1")
    if history and float(history[-1].get("score", 0.0)) >= threshold:
        return {"stop": True, "reason": "threshold_met"}
    if len(history) >= max_iterations:
        return {"stop": True, "reason": "max_iterations"}
    if not history:
        return {"stop": False, "reason": "continue"}
    latest = history[-1]
    if latest.get("requires_user_decision", False):
        return {"stop": True, "reason": "user_decision_required"}
    if latest.get("non_recoverable_failure", False):
        return {"stop": True, "reason": "non_recoverable_failure"}
    if len(history) >= 3:
        first_gain = float(history[-2].get("score", 0.0)) - float(history[-3].get("score", 0.0))
        second_gain = float(history[-1].get("score", 0.0)) - float(history[-2].get("score", 0.0))
        if first_gain < MATERIAL_IMPROVEMENT and second_gain < MATERIAL_IMPROVEMENT:
            return {"stop": True, "reason": "no_material_improvement"}
    return {"stop": False, "reason": "continue"}
