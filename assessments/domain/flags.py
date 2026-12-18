"""Which feature flags the browser still sees switched on during an assessment.

The list names what stays on, so a flag added later is off until someone
decides otherwise.
"""

from typing import AbstractSet, Dict, Mapping

from assessments.constants import AssessmentFeature

_OPEN_FLAGS = frozenset({"enable_litellm_wallet"})

_FEATURE_FLAGS: Mapping[AssessmentFeature, str] = {
    AssessmentFeature.ARTIFACTS: "enable_artifacts",
    AssessmentFeature.IMAGE_GENERATION: "enable_image_generation",
}


def restrict_flags(
    flags: Mapping[str, bool], allowed_features: AbstractSet[str]
) -> Dict[str, bool]:
    """``flags`` with everything the assessment locks switched off."""
    open_flags = _OPEN_FLAGS.union(
        flag for feature, flag in _FEATURE_FLAGS.items() if feature in allowed_features
    )
    return {key: enabled and key in open_flags for key, enabled in flags.items()}
