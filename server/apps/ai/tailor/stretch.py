"""What a stretch of the tailoring graph may cost, so the run layer can check the budget before it starts one.

The contract (the spec's "Cost" section). A stretch runs from where a request starts or resumes the graph to the next
pause, or to the end. No pause is guaranteed (`find_gaps` and a fact-check may ask nothing), so a stretch is priced
to the end of the run: the worst case is the longest path the graph can take from its next node without pausing.

    from the start (next node `select`)          select, gaps, rewrite, fact_check, score, rewrite, fact_check, score
    after a gap pause (next `ask`, 0 rewrites)   rewrite, fact_check, score, rewrite, fact_check, score
    after a conflict pause (`ask`, 1 rewrite)    rewrite, fact_check, score

What the run layer (the streaming endpoints) must do to keep it (the full contract is in `runs.py`'s docstring):

- Preflight once per request, before it starts, resumes, or continues the graph: `ledger.preflight` with
  `cost_of(stretch_from(snapshot), input_bound(...))`, where `snapshot` is the graph's own state read while holding
  the lease (`stretch_from` also covers a new run, which has no checkpoint, and a worker that died between saving a
  node's writes and its checkpoint). A refusal answers the normal friendly 429 and nothing runs.
- Never stop a stream at `find_gaps` or `fact_check` when they ask nothing (the graph has no `interrupt_after`, and the
  run layer must not add one or split the stream there). So a refusal can only come before a stretch starts, never
  after the visitor answered and before the next pause.
- Hold no reservation across a pause: each call still reserves and settles its own worst case in `service._call`,
  priced from the exact request. That per-call reservation is the real guard on the dollar caps; this preflight is
  the check that refuses up front. It reads without reserving, so a concurrent spender can still use the room between
  the preflight and a call: the no-strand promise is best effort.

Each call is priced as `service._call` reserves it for these steps: one attempt (the server-side fallback is off for
the workflow), the step's model, and its full `TAILOR_MAX_TOKENS` reply.
"""

from __future__ import annotations

import json
from collections.abc import Sequence

from django.conf import settings

from apps.ai import prompts, service
from apps.ai.pricing import Attempt, input_token_bound, reservation_micros

from . import calls, schemas
from .graph import MAX_REWRITES

# Where a stretch starts: the next node and the rewrites done so far, by name. A gap pause and a conflict pause both
# resume at `ask`; they differ in how many rewrites are left.
STARTS = {"start": ("select", 0), "after_gaps": ("ask", 0), "after_conflict": ("ask", 1)}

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
# LangGraph's name for the node before `select` (a run that stopped before its first step).
_START_NODE = "__start__"
_NODES = frozenset({_START_NODE, "select", "find_gaps", "ask", "rewrite", "fact_check", "score", "finish"})


def _node(next_node: str | Sequence[str]) -> str | None:
    """One node name from a name or from `StateSnapshot.next` (a tuple). None for an empty tuple: nothing runs."""
    if isinstance(next_node, str):
        name = next_node
    else:
        names = tuple(next_node)
        if not names:
            return None
        if len(names) != 1 or not isinstance(names[0], str):
            raise ValueError(f"The tailoring graph runs one node at a time, got {names!r}")
        name = names[0]
    if name not in _NODES:
        raise ValueError(f"{name!r} is not a node of the tailoring graph")
    return name


def steps(next_node: str | Sequence[str], rewrites: int) -> tuple[str, ...]:
    """The calls (TAILOR_MAX_TOKENS keys) the graph can make from `next_node`, with `rewrites` done, until the run ends,
    in the worst case: every step asks nothing (no pause) and the score is never good enough while another rewrite is
    allowed. Any node of the graph is accepted, so a run picked up mid-stretch is priced from where it stands; `ask`
    makes no call and passes to `rewrite`. ValueError for a name that is not a node."""
    node = _node(next_node)
    out: list[str] = []
    while node is not None:
        if node in (_START_NODE, "select"):
            out.append("select")
            node = "find_gaps"
        elif node == "find_gaps":
            out.append("gaps")
            node = "rewrite"  # with or without questions: `ask` adds no call
        elif node == "ask":
            node = "rewrite"
        elif node == "rewrite":
            out.append("rewrite")
            rewrites += 1
            node = "fact_check"
        elif node == "fact_check":
            out.append("fact_check")
            node = "score"  # asking would pause, which only ends the stretch sooner
        elif node == "score":
            out.append("score")
            node = "rewrite" if rewrites < MAX_REWRITES else None  # `finish` makes no call
        else:  # finish
            node = None
    return tuple(out)


def stretch_from(snapshot) -> tuple[str, ...]:
    """The calls the graph can make from where `snapshot` (`app.get_state(config)` of the run's thread, read while
    holding the lease) stands until the run ends, in the worst case: what the run layer preflights before it starts,
    resumes, or continues a run. Price it with `cost_of`.

    - No checkpoint at all (`snapshot.created_at` is None, or no `checkpoint_id` in `snapshot.config`): a new run, so
      the whole run from `select`.
    - `snapshot.next` set: `steps(next, values["rewrites"])`, as for a pause (`("ask",)`) or a normal checkpoint.
    - `snapshot.next` empty with tasks: those tasks already ran. LangGraph leaves a task out of `next` once its writes
      are saved, and `values` already hold those writes; this is the window where a worker died after a node's
      writes were saved but before the checkpoint after it. The calls are the ones after that node, with the rewrite
      counter as it was before it (a finished `rewrite` has already counted itself).
    - Neither: the run has finished, nothing is left.

    ValueError for more than one task (the graph runs one node at a time) or a name that is not a node."""
    configurable = (getattr(snapshot, "config", None) or {}).get("configurable") or {}
    if snapshot.created_at is None or not configurable.get("checkpoint_id"):
        return steps("select", 0)
    values = snapshot.values if isinstance(snapshot.values, dict) else {}
    rewrites = values.get("rewrites") or 0
    if snapshot.next:
        return steps(snapshot.next, rewrites)
    done = tuple(task.name for task in snapshot.tasks or ())
    if not done:
        return ()
    node = _node(done)
    if node == _START_NODE:
        return steps("select", 0)  # the input is saved; select runs next
    if node in ("ask", "finish"):
        return steps(node, rewrites)  # neither makes a call: the rest follows from it
    return steps(node, rewrites - (1 if node == "rewrite" else 0))[1:]  # drop the call that already ran


def cost_of(planned: Sequence[str], bound_tokens: int) -> int:
    """The most a sequence of calls (TAILOR_MAX_TOKENS keys, from `steps` or `stretch_from`) could reserve, with
    `bound_tokens` as every call's input."""
    return sum(call_micros(step, bound_tokens) for step in planned)


def call_micros(step: str, bound_tokens: int) -> int:
    """One step's worst case: a single attempt at its model with its full reply cap."""
    model = settings.AI_MODEL_TAILOR if step in _SONNET_STEPS else settings.AI_MODEL_SIMPLE
    return reservation_micros([Attempt(model, settings.TAILOR_MAX_TOKENS[step])], bound_tokens)


def cost_micros(next_node: str | Sequence[str], rewrites: int, bound_tokens: int) -> int:
    """The most the stretch starting at `next_node` (a node name or `StateSnapshot.next`), with `rewrites` done, could
    reserve, with `bound_tokens` as every call's input: what the run layer preflights before starting or resuming."""
    return cost_of(steps(next_node, rewrites), bound_tokens)


def input_bound(entries: list[dict], posting: str) -> int:
    """One input-token bound for every call in a run, from `pricing.input_token_bound` on a request at least as large
    as the largest of the five: the longest system prompt, the bank block as the calls send it, the posting, an
    allowance for the step's own text and today's date, room for the draft or the rewrite notes (no call carries
    both), and the largest output schema.

    Why the draft's room is enough. The room is the larger of the bank block's size and the notes allowance, in
    bytes. It is not true that a draft is no bigger than the bank: a small bank can be written up as many bullets and
    skills, each with UUID citations, so the draft can outgrow its bank block. The bound holds because it is counted
    in UTF-8 bytes, and a token is never shorter than one byte (in practice bytes overstate tokens three to four
    times): the draft is the rewrite's reply, re-rendered, so it has about as many tokens as that reply, at most
    `TAILOR_MAX_TOKENS["rewrite"]` (3000 by default), while the room is at least the notes allowance (12500 bytes, so
    at least 12500 tokens of room). The role headings and line labels the rendering adds are bank text and short
    tags, covered by the same byte-for-token slack in the rest of the request. Raising the rewrite cap far past the
    notes allowance would need a bigger room.

    What the preflight prices against what each call reserves. `service._call` reserves every call from the exact
    request, also counted in bytes (`pricing.input_token_bound`). A fact-check's draft is rendered with line labels
    and UUID citations, which cost more bytes per token than prose, so a draft at the rewrite cap can approach the
    draft room in bytes, and one fact-check's own reservation can then come close to (or, in an extreme case, pass)
    its share of this price. The whole-stretch price stays covered: the calls before it in the stretch have already
    settled at their real cost, far below their priced share (in the live eval run a workflow run settled at a fifth
    to an eighth of what it reserved: p50 $0.02 against $0.17), so the room the preflight confirmed still holds the
    rest."""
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
