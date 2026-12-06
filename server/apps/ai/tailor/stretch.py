"""What a stretch of the tailoring graph may cost, so the run layer can check the budget before it starts one.

A stretch runs from where the graph starts or resumes to the next node that can pause the run (`find_gaps`,
`fact_check`) or to the end. The run layer checks the dollar room before each one (it holds no reservation across
a pause) at one of three nodes:

    select   select + find_gaps                 (a new run)
    rewrite  rewrite + fact_check               (after a pause: `get_state().next` is ("ask",), and `ask` passes
                                                 straight to `rewrite`; also after `find_gaps` asks nothing)
    score    score, plus rewrite + fact_check   (after a fact-check that asks nothing; the rewrite only while
             when rewrites < MAX_REWRITES        another one is allowed)

Each call is priced as `service._call` reserves it for these steps: one attempt (the server-side fallback is off for
the workflow), the step's model, and its full `TAILOR_MAX_TOKENS` reply. The real guard is still the per-call
reservation in `service._call`, priced from the exact request; this is the preflight that refuses up front.
"""

from __future__ import annotations

import json

from django.conf import settings

from apps.ai import prompts, service
from apps.ai.pricing import Attempt, input_token_bound, reservation_micros

from . import calls, schemas
from .graph import MAX_REWRITES

STARTS = ("select", "rewrite", "score")

_SONNET_STEPS = frozenset({"rewrite", "fact_check"})  # select, gaps, and score run on the simple model
_SYSTEMS = (prompts.TAILOR_SELECT, prompts.TAILOR_GAPS, prompts.TAILOR_REWRITE, prompts.TAILOR_FACT_CHECK,
            prompts.TAILOR_SCORE)
_SCHEMAS = (schemas.SELECT_SCHEMA, schemas.GAPS_SCHEMA, schemas.REWRITE_SCHEMA, schemas.FACT_CHECK_SCHEMA,
            schemas.SCORE_SCHEMA)
# Rewrite notes at their most: every finding, every advice line, and a declined topic per question that can be asked
# (gap and conflict), each line cut to the notes limit.
_NOTES_ALLOWANCE = calls._NOTE_CHARS * (calls.MAX_FINDINGS + calls.MAX_ADVICE + 2 * calls.MAX_QUESTIONS)
# The step's own instruction line and tag names, measured generously.
_INSTRUCTION_ALLOWANCE = 500


def steps(next_node: str, rewrites: int) -> tuple[str, ...]:
    """The calls (TAILOR_MAX_TOKENS keys) a stretch starting at `next_node` may make. ValueError for any node a
    stretch doesn't start at."""
    if next_node == "select":
        return ("select", "gaps")
    if next_node == "rewrite":
        return ("rewrite", "fact_check")
    if next_node == "score":
        return ("score",) + (("rewrite", "fact_check") if rewrites < MAX_REWRITES else ())
    raise ValueError(f"A stretch can't start at {next_node!r}; it starts at one of {', '.join(STARTS)}")


def call_micros(step: str, bound_tokens: int) -> int:
    """One step's worst case: a single attempt at its model with its full reply cap."""
    model = settings.AI_MODEL_TAILOR if step in _SONNET_STEPS else settings.AI_MODEL_SIMPLE
    return reservation_micros([Attempt(model, settings.TAILOR_MAX_TOKENS[step])], bound_tokens)


def cost_micros(next_node: str, rewrites: int, bound_tokens: int) -> int:
    """The most the stretch starting at `next_node` could reserve, with `bound_tokens` as every call's input."""
    return sum(call_micros(step, bound_tokens) for step in steps(next_node, rewrites))


def input_bound(entries: list[dict], posting: str) -> int:
    """One input-token bound for every call in a run, from `pricing.input_token_bound` on a request at least as large
    as the largest of the five: the longest system prompt, the bank block as the calls send it, the posting, an
    allowance for the step's own text and today's date, and room for the larger of the draft (the bank block's size
    again: a draft is written from the bank) and the rewrite notes (no call carries both), plus the largest output
    schema. Byte length counts every byte as a token, so it overstates the real count several times over."""
    shown = calls._bounded(entries)
    room = max(len(calls._render(shown).encode()), _NOTES_ALLOWANCE)
    rest = "\n\n".join([
        "x" * _INSTRUCTION_ALLOWANCE,
        service._today_line(),
        service._tagged("job_description", posting),
        service._tagged("draft", "x" * room),
    ])
    effort = max(settings.TAILOR_EFFORT.values(), key=len)
    schema = max(_SCHEMAS, key=lambda s: len(json.dumps(s, ensure_ascii=False).encode()))
    return input_token_bound(
        system=max(_SYSTEMS, key=lambda s: len(s.encode())),
        messages=[{"role": "user", "content": calls._content(shown, rest)}],
        output_config={"effort": effort, **service._json_format(schema)},
    )
