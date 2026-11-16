"""Brok Video Talk: a turn-based audiovisual conversation (camera + microphone -> AI -> spoken reply).

Honest scope: this is *near-real-time turn taking* (record an utterance, transcribe it, answer, speak), NOT a
continuous video-understanding stream. A camera frame is attached to a turn only when the user consented AND the
active AI provider declares vision support; otherwise the turn is text-only and the UI says so.
"""
