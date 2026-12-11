"""Which models a run uses: the deployment's own host while it answers, else hosted ones (STU-2086).

The policy's opt-in `model_route:` block names two sets of environment variables, the ones
`.studio/` interpolates. The probe asks for a one-token completion rather than a model list:
a wedged GPU still lists its models.
"""

import json
import logging
import os
import urllib.error
import urllib.request
from dataclasses import dataclass

# Set for the whole run, so every child reads the one decision. It decides the
# anonymization scope too: a stage that probed again could send cleartext to a hosted model.
ROUTE_ENV = "EMAIL_CLASSIFIER_MODEL_ROUTE"
LOCAL = "local"
FALLBACK = "fallback"

# Room for a model still loading, or for the two slots of a busy one.
_PROBE_TIMEOUT = 60

_log = logging.getLogger("email_classifier.model_route")


@dataclass(frozen=True)
class ModelRoute:
    url: str
    model: str
    local: dict[str, str]
    fallback: dict[str, str]
    # The scope a hosted model's mail is tokenized under, when a local one's is not.
    fallback_scope: str | None = None


def answers(route: ModelRoute) -> bool:
    request = urllib.request.Request(
        route.url.rstrip("/") + "/v1/chat/completions",
        data=json.dumps({
            "model": route.model, "max_tokens": 1,
            "messages": [{"role": "user", "content": "ok"}],
        }).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=_PROBE_TIMEOUT):
            return True
    except (OSError, urllib.error.URLError, ValueError) as exc:
        _log.warning("%s does not answer on %s: %s", route.model, route.url, exc)
        return False


def environment(route: ModelRoute | None) -> dict[str, str]:
    """What to add to a child's environment; empty when a parent already decided."""
    if route is None or os.environ.get(ROUTE_ENV):
        return {}
    if answers(route):
        return {**route.local, ROUTE_ENV: LOCAL}
    return {**route.fallback, ROUTE_ENV: FALLBACK}
