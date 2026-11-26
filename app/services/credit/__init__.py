"""
Creator credit scoring engine for lenders (NBFC / bank underwriting).

This is deliberately separate from the investor-facing `analyzer` service.
The analyzer answers "is this creator a good investment?" (upside).
This answers the opposite question a lender asks: "can this creator repay?"
(downside / repayment risk), and returns it in a form an underwriter can act on
and audit: a 300-900 score, risk band, indicative PD, a recommended credit
limit, risk-based pricing, decision, and adverse-action reason codes.

The decision is 100% deterministic (a transparent scorecard) — no LLM in the
scoring path — so every number is reproducible and auditable, which is what
fair-lending / RBI reason-code requirements demand.
"""

from app.services.credit.engine import (
    MODEL_VERSION,
    score_creditworthiness,
)
from app.services.credit.features import (
    CreditFeatures,
    features_from_analysis,
    features_from_dict,
)

__all__ = [
    "MODEL_VERSION",
    "score_creditworthiness",
    "CreditFeatures",
    "features_from_analysis",
    "features_from_dict",
]
