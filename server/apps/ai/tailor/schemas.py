"""Structured-output schemas for the five tailor calls (`output_config.format`).

Every property is required and every object sets `additionalProperties: false` (the API allows at most 24 optional
fields per schema, and these have none). Where a value may be absent the prompt asks for "" and the normalizer in
`calls.py` turns it into None, so no schema needs a nullable type.
"""

from apps.ai.service import _obj

_STR = {"type": "string"}
_IDS = {"type": "array", "items": _STR}

SELECT_SCHEMA = _obj({"entry_ids": _IDS})

GAPS_SCHEMA = _obj({
    "questions": {"type": "array", "items": _obj({
        "kind": {"type": "string", "enum": ["gap", "number"]},
        "topic": _STR,
        "entry_id": {"type": "string", "description": 'The entry a number question is about; "" for a gap.'},
        "text": _STR,
    })},
})

_CITED = _obj({"text": _STR, "entry_ids": _IDS})

REWRITE_SCHEMA = _obj({
    "summary": _STR,
    "roles": {"type": "array", "items": _obj({
        "entry_id": _STR,
        "bullets": {"type": "array", "items": _CITED},
    })},
    "skills": {"type": "array", "items": _CITED},
})

FACT_CHECK_SCHEMA = _obj({
    "findings": {"type": "array", "items": _obj({
        "ref": {"type": "string", "description": 'The draft line\'s reference, for example "b3", "k2", or "summary".'},
        "claim": _STR,
        "problem": {"type": "string", "enum": ["untraceable", "conflict"]},
        "entry_id": {"type": "string", "description": 'The entry a conflict disagrees with; otherwise "".'},
        "question": {"type": "string", "description": 'A question for the person, or "".'},
    })},
})

SCORE_SCHEMA = _obj({
    "match_score": {"type": "integer", "description": "0-100: how well the draft matches the posting."},
    "good_enough": {"type": "boolean"},
    "advice": {"type": "array", "items": _STR},
})
