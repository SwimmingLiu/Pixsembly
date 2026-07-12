#!/usr/bin/env python3
from __future__ import annotations


MATERIAL_IMPROVEMENT = 0.01


def should_stop(history: list[dict], max_iterations: int, threshold: float) -> dict:
    """Return the first applicable terminal condition for a verification history."""
    if not history:
        return {"stop": False, "reason": "continue"}
    latest = history[-1]
    if latest.get("requires_user_decision", False):
        return {"stop": True, "reason": "user_decision_required"}
    if latest.get("non_recoverable_failure", False):
        return {"stop": True, "reason": "non_recoverable_failure"}
    if float(latest.get("score", 0.0)) >= threshold:
        return {"stop": True, "reason": "threshold_met"}
    if len(history) >= max_iterations:
        return {"stop": True, "reason": "max_iterations"}
    if len(history) >= 3:
        first_gain = float(history[-2].get("score", 0.0)) - float(history[-3].get("score", 0.0))
        second_gain = float(history[-1].get("score", 0.0)) - float(history[-2].get("score", 0.0))
        if first_gain < MATERIAL_IMPROVEMENT and second_gain < MATERIAL_IMPROVEMENT:
            return {"stop": True, "reason": "no_material_improvement"}
    return {"stop": False, "reason": "continue"}
