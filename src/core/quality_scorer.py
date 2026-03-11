"""
COMET-Kiwi Quality Estimation for translation segments.

Uses Unbabel/wmt22-cometkiwi-da (reference-free) to score source+translation pairs.
Forced to CPU (gpus=0) to keep the GPU free for LLM inference.
"""

import logging
import os
from typing import List, Dict, Optional

logger = logging.getLogger(__name__)

# Quality threshold: segments scoring at or above this are accepted directly.
DEFAULT_QUALITY_THRESHOLD = 0.80


class CometKiwiScorer:
    """Lazy-loading wrapper around the COMET-Kiwi model."""

    MODEL_NAME = "Unbabel/wmt22-cometkiwi-da"

    def __init__(self, threshold: float = DEFAULT_QUALITY_THRESHOLD):
        self.threshold = threshold
        self._model = None

    def _ensure_model(self):
        """Download / load the model on first use."""
        if self._model is not None:
            return

        logger.info("Loading COMET-Kiwi model (CPU-only) — first call may download ~1 GB...")

        # Set HF token so gated models can be accessed
        hf_token = os.environ.get("HF_TOKEN", "")
        if hf_token:
            os.environ["HUGGING_FACE_HUB_TOKEN"] = hf_token

        from comet import download_model, load_from_checkpoint

        model_path = download_model(self.MODEL_NAME)
        self._model = load_from_checkpoint(model_path)
        logger.info("COMET-Kiwi model loaded successfully (CPU mode).")

    def score_segment(self, source: str, translation: str) -> float:
        """
        Score a single source/translation pair.

        Returns a float score (typically 0.0 – 1.0 for cometkiwi-da).
        """
        self._ensure_model()

        data = [{"src": source, "mt": translation}]
        output = self._model.predict(data, gpus=0, batch_size=1)

        # output.scores is a list of per-sample scores
        score = output.scores[0] if output.scores else 0.0
        return float(score)

    def score_batch(self, pairs: List[Dict[str, str]]) -> List[float]:
        """
        Score multiple source/translation pairs at once.

        Each dict must have keys "src" and "mt".
        Returns list of float scores.
        """
        self._ensure_model()

        if not pairs:
            return []

        output = self._model.predict(pairs, gpus=0, batch_size=len(pairs))
        return [float(s) for s in output.scores]

    def passes_threshold(self, score: float) -> bool:
        """True when the score meets or exceeds the configured threshold."""
        return score >= self.threshold

    def classify(self, score: float) -> str:
        """Return 'translated' or 'needs-review-translation' based on threshold."""
        return "translated" if self.passes_threshold(score) else "needs-review-translation"

    def get_rating_label(self, score: float) -> str:
        """Human-readable quality label for display."""
        if score >= 0.90:
            return "Excellent"
        elif score >= 0.80:
            return "Good"
        elif score >= 0.70:
            return "Acceptable"
        elif score >= 0.60:
            return "Marginal"
        else:
            return "Poor"
