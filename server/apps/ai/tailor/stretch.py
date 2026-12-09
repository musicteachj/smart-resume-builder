"""What a stretch of the tailoring graph may cost, so the run layer can check the budget before it starts one.

The contract (the spec's "Cost" section). A stretch runs from where a request starts or resumes the graph to the next
pause, or to the end. No pause is guaranteed (`find_gaps` and a fact-check may ask nothing), so a stretch is priced
to the end of the run: the worst case is the longest path the graph can take from its next node without pausing.

    from the start (next node `select`)          select, gaps, rewrite, fact_check, score, rewrite, fact_check, score
    after a gap pause (next `ask`, 0 rewrites)   rewrite, fact_check, score, rewrite, fact_check, score
    after a conflict pause (`ask`, 1 rewrite)    rewrite, fact_check, score

What the run layer (the streaming endpoints) must do to keep it (the full contract is in `runs.py`'s docstring):

- Preflight once per request, before it starts, resumes, or continues the graph: `ledger.preflight` with
  `runs.preflight_micros(run, snapshot, entries)` (which calls `preflight_micros` here), where `snapshot` is the
  graph's own state read while holding the lease and `entries` is the bank the request read once and sends
  (`stretch_from` also covers a new run, which has no checkpoint, and a worker that died between saving a node's
  writes and its checkpoint). A refusal answers the normal friendly 429 and nothing runs.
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
from collections import Counter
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
# Bytes of draft room per token of the rewrite's reply cap (see `input_bound`). An estimate, not a bound: a rendered
# draft usually runs about three to four bytes per token (prose, line labels, UUID citations). A draft that lists many
# roles with few bullets each can run past it, since each role's heading in the fact-check and score copies is bank
# text (title, employer, place, dates) that the reply never wrote. That can only make one call reserve more than its
# share of the preflight: every call still reserves its own worst case in `service._call` before it is sent, so the
# dollar caps hold; what is at risk is only the promise that a run passing the preflight is never stranded mid-way.
_DRAFT_BYTES_PER_TOKEN = 4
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


def preflight_micros(snapshot, bank: list[dict], posting: str, *, answer_ids: Sequence[str] = ()) -> int:
    """What the run layer preflights before it starts, resumes, or continues a run: the stretch from `snapshot`
    (`stretch_from`) priced with `input_bound` on the bank the graph will use. The one place this is decided, so a
    view can't price the wrong bank.

    `bank` is the current bank (`entry_dicts` shape). A stretch that starts at `ask` is resumed with a payload that
    carries the current bank, so the graph uses `bank`. Any other stretch (a new run aside) continues with the bank
    saved in the checkpoint's state (`snapshot.values["entries"]`, the bank as of the last pause or the start), which
    may be larger than the current one if the person deleted entries since: it is priced on whichever of the two
    gives the larger bound. `answer_ids` as in `input_bound`."""
    planned = stretch_from(snapshot)
    if not planned:
        return 0
    bound = input_bound(bank, posting, answer_ids=answer_ids)
    values = snapshot.values if isinstance(getattr(snapshot, "values", None), dict) else {}
    saved = values.get("entries")
    if tuple(getattr(snapshot, "next", ()) or ()) != ("ask",) and isinstance(saved, list) and saved:
        bound = max(bound, input_bound(saved, posting, answer_ids=answer_ids))
    return cost_of(planned, bound)


def smallest_micros(snapshot) -> int:
    """The stretch `preflight_micros` prices from `snapshot`, priced the same way with an empty bank and an empty
    posting: the least a run standing where this one stands could need. A guest whose spend plus this passes their
    cap can't run this stretch at any size (their allowance is used); one under it was refused only for the size of
    the bank or the posting. Input is priced by UTF-8 bytes, so a bank or posting in a non-Latin script costs two to
    three times as much as the same length in English."""
    planned = stretch_from(snapshot)
    return cost_of(planned, input_bound([], "")) if planned else 0


def _json_size(text: str) -> int:
    """The bytes `text` takes inside the JSON body `pricing.input_token_bound` measures (escapes included)."""
    return len(json.dumps(text, ensure_ascii=False).encode()) - 2


def bank_ceiling(entries: list[dict]) -> int:
    """The most bytes (as `pricing.input_token_bound` counts them) any bank block a call can send from `entries` takes,
    whatever the select step chose and in whatever order the graph bounds them.

    Every call cuts what it is given with `calls._bounded` (no keep ids), so a block it sends is at most
    TAILOR_BANK_MAX_CHARS characters, all of them characters of the entries' own text, the separators between them,
    and the tag around them. So it is never larger than the TAILOR_BANK_MAX_CHARS most expensive of those characters
    (each costed as it is escaped in JSON; a "<" as the three-byte "‹" `service._tagged` may turn it into), and never
    larger than all of them. Order-independent, so it holds for every subset the graph can choose."""
    sep = calls._SEPARATOR * max(len(entries) - 1, 0)
    chars = Counter("".join(calls._entry_text(e) for e in entries) + sep + calls._render([]))
    left, total = settings.TAILOR_BANK_MAX_CHARS, 0
    for cost, count in sorted(((max(_json_size(c), 3 if c == "<" else 0), n) for c, n in chars.items()),
                              reverse=True):
        take = min(count, left)
        total, left = total + cost * take, left - take
        if not left:
            break
    return total


def input_bound(entries: list[dict], posting: str, *, answer_ids: Sequence[str] = ()) -> int:
    """One input-token bound for every call in a run, from `pricing.input_token_bound` on a request at least as large
    as the largest of the five: the longest system prompt, the bank block as the calls send it, the posting, an
    allowance for the step's own text and today's date, room for the draft or the rewrite notes (no call carries
    both), and the largest output schema.

    The bank term is the larger of two sizes. `bank_ceiling(entries)`: the most any call can send, whatever the select
    step chose (the graph bounds the selected entries first, so its set can be larger than the whole bank cut in bank
    order; the ceiling doesn't depend on that order). And the bank cut as the graph cuts it after a pause, with
    `answer_ids` (the entries the person's answers saved, `runs.answer_entry_ids(run.answers)`, the same ids the
    resume payload carries) placed first: that set is never dropped by the graph's own bound, so if the answers alone
    pass the limit it can be larger (each call still cuts it to the limit, so this only over-prices).

    Units. Everything here is measured in bytes as `pricing.input_token_bound` counts them (UTF-8, after JSON
    escapes), and it counts each byte as one token (a token is never shorter than one byte; in practice bytes overstate
    tokens three to four times). So N bytes of room price N tokens, and a draft of N tokens is at least N bytes.

    Why the draft's room is enough. The room is the largest of the bank term, the notes allowance (12500 bytes), and
    `_DRAFT_BYTES_PER_TOKEN` (4) bytes per token of `TAILOR_MAX_TOKENS["rewrite"]` (3000 by default, so 12000
    bytes). It is not true that a draft is no bigger than the bank: a small bank can be written up as many bullets
    and skills, each with UUID citations, so the draft can outgrow its bank block. The draft is the rewrite's reply,
    re-rendered, so it has about as many tokens as that reply, at most the rewrite cap; the room holds four bytes
    (four tokens of price) for each of those tokens, for any configured cap. Four bytes per token is an estimate,
    not a bound (see `_DRAFT_BYTES_PER_TOKEN` for the case that can pass it and why the dollar caps hold anyway).

    What the preflight prices against what each call reserves. `service._call` reserves every call from the exact
    request, also counted in bytes (`pricing.input_token_bound`), before it is sent; that reservation is what keeps
    the dollar caps, and it never depends on this estimate. The bank term here is a true ceiling. The draft room is
    the estimate: a draft past four bytes per token can make one fact-check or score reserve more than its share of
    this price. Then only the promise that a run passing the preflight finishes without a budget refusal is at risk,
    and the calls before it in the stretch have usually settled far below their share (in the live eval run a
    workflow run settled at a fifth to an eighth of what it reserved: p50 $0.02 against $0.17)."""
    kept = calls._render(calls._bounded(entries, keep_ids=answer_ids))
    bank = max(_json_size(kept), bank_ceiling(entries))
    room = max(bank, _NOTES_ALLOWANCE, _DRAFT_BYTES_PER_TOKEN * settings.TAILOR_MAX_TOKENS["rewrite"])
    rest = "\n\n".join([
        "x" * _INSTRUCTION_ALLOWANCE,
        service._today_line(),
        calls._posting(posting),  # as the calls send it (an id marker defused into a longer character)
        service._tagged("draft", "x" * room),
    ])
    content = calls._content([], rest)
    content[0] = {**content[0], "text": "x" * bank}  # the bank block's place, at its most (one byte per "x")
    effort = max(settings.TAILOR_EFFORT.values(), key=len)
    schema = max(_SCHEMAS, key=lambda s: len(json.dumps(s, ensure_ascii=False).encode()))
    return input_token_bound(
        system=max(_SYSTEMS, key=lambda s: len(s.encode())),
        messages=[{"role": "user", "content": content}],
        output_config={"effort": effort, **service._json_format(schema)},
    )
