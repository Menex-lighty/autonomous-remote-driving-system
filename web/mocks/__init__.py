"""In-repo mock implementations of the extension-point contracts.

These make ``git clone && pip install && python -m web.app --mock`` produce a
fully working web UI with no external control stack, simulator, or CV weights.
They are the default plugins (see :data:`web.config.DEFAULTS`).
"""
