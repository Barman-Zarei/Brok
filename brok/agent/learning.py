"""Learning mode: teach instead of dumping code. Builds prompts for each learning step."""

from __future__ import annotations

from ..languages import english_name

STEPS = ("explain", "example", "exercise", "hint", "solution", "quiz")

_TEMPLATES: dict[str, str] = {
    "explain": "Explain '{topic}' to a beginner in simple terms, step by step. No code dump; use an analogy.",
    "example": "Give one small, runnable example of '{topic}' and walk through it line by line.",
    "exercise": "Create ONE short practice exercise about '{topic}'. Do NOT include the solution.",
    "hint": "The learner is stuck on an exercise about '{topic}'. Give a small hint only, not the answer.",
    "solution": "Show the full solution for the exercise about '{topic}' and explain why it works.",
    "quiz": "Ask 3 short multiple-choice questions about '{topic}'. Do NOT reveal answers until the learner replies.",
}


def learning_prompt(step: str, topic: str, language: str = "fa") -> str:
    if step not in _TEMPLATES:
        raise ValueError(f"unknown learning step: {step}")
    lang = (
        f"Respond in {english_name(language)}; keep code and identifiers in English."
        if language and language != "en"
        else ""
    )
    return f"{_TEMPLATES[step].format(topic=topic)} {lang}".strip()
