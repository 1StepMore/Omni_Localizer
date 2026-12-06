"""Single source of truth for OL default values.

Keep defaults that are shared across entry points here so the API surface and
the generated config template can never drift apart (OL#253).
"""

# LQA costs extra judge calls; opt in explicitly.
DEFAULT_ENABLE_LQA = False
