#!/usr/bin/env python3
"""Run a batch command on the models its deployment's `model_route` picks (STU-2086).

Usage: scripts/with_model_route.py <command> [args...]
"""

import logging
import os
import sys

from email_classifier import deployment, model_route
from email_classifier.stage1.policy import load_policy


def main(argv: list[str]) -> None:
    if not argv:
        sys.exit("usage: with_model_route.py <command> [args...]")
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(message)s")
    route = load_policy(deployment.ROOT / "rules" / "policy.yaml").model_route
    chosen = model_route.environment(route)
    if chosen:
        logging.info("[model-route] %s", chosen[model_route.ROUTE_ENV])
    os.execvpe(argv[0], argv, {**os.environ, **chosen})


if __name__ == "__main__":
    main(sys.argv[1:])
