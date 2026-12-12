"""IKEA Scraper: the offer scanner (src.scanner) and the admin GUI (src.gui)."""

import os

#: Version of the running code (/health, scanner heartbeat, GUI, User-Agent).
#: No version is committed: release images get it from the release tag at
#: build time (Dockerfile ``ARG VERSION`` -> ``IKS_VERSION``); anything else,
#: e.g. a source checkout, is a development build.
__version__ = os.environ.get("IKS_VERSION", "").strip() or "0.0.0-dev"
