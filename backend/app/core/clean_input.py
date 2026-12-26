"""
Refuses request bodies holding values the rest of the app can't carry.

JSON allows a few things Postgres, the task queue or our own answer can't:
  - a NUL character in a string: Postgres refuses to store or compare it
  - half of a surrogate pair ("\\ud800"): not writable as UTF-8 anywhere
  - NaN and Infinity (Python's parser accepts them): not valid in a JSON answer
  - thousands of nested lists: whatever walks them runs out of stack
Each of them turned into a 500 somewhere past the model, a different place
for every form. Checked here once, before the form's own rules: FastAPI
quotes the refused value back in its 422, so a rule that says "not a number"
about NaN would fail while saying it.
"""

import math

from fastapi import HTTPException, Request, status

# The deepest real body is an edited workout: a target, in a step, in a
# repeat, in the list of steps, in the spec.
MAX_DEPTH = 20

UNREADABLE = "יש בטקסט תו שאי אפשר לשמור. אפשר למחוק אותו ולנסות שוב."


def _carries(text: str) -> bool:
    if "\x00" in text:
        return False
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def is_clean(value) -> bool:
    # A list of what is left to look at, not recursion: the nesting is the sender's choice.
    waiting = [(value, 0)]
    while waiting:
        node, depth = waiting.pop()
        if depth > MAX_DEPTH:
            return False
        if isinstance(node, str):
            if not _carries(node):
                return False
        elif isinstance(node, float):
            if not math.isfinite(node):
                return False
        elif isinstance(node, dict):
            for key, child in node.items():
                waiting += [(key, depth + 1), (child, depth + 1)]
        elif isinstance(node, list):
            waiting += [(child, depth + 1) for child in node]
    return True


async def require_clean_input(request: Request) -> None:
    """A dependency for a router, or for the whole app."""
    if getattr(request.scope.get("route"), "body_field", None) is None:
        return  # the route reads no body, so neither do we
    try:
        # Already read and parsed by FastAPI for this same request.
        body = await request.json()
    except (ValueError, RecursionError):
        # FastAPI answers broken JSON itself; what gets here wasn't sent as JSON.
        body = None if not await request.body() else math.nan
    if not is_clean(body):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=UNREADABLE)
