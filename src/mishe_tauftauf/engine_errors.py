"""Engine failure classes shared without importing the wake dispatcher."""


class EngineNotStarted(Exception):
    """The engine command never started, so it had no effect."""


class EngineRejected(EngineNotStarted):
    """The engine ran, but its model refused before any tool call: no effect, and the candidate is unusable now."""


class EngineUnavailable(EngineNotStarted):
    """No routed candidate is currently admitted; the owed wake must wait."""


class EngineExhausted(EngineRejected):
    """The account behind the candidate is out of quota (HTTP 402, insufficient balance, usage limit).

    Not a per-model refusal: every role and model on that account fails the same way until its window resets,
    so the router cools the account, not just the candidate for the role.
    """


class EngineRateLimited(EngineRejected):
    """The provider refused with a rate limit (HTTP 429) before any tool call.

    No effect happened, so the wake falls through to the next candidate at once. The cool-off it
    leaves is short and scoped to the role that hit the limit: the same provider may serve
    another role minutes later, and a quota window would be the wrong remedy (operator DM 299311).
    """


class EngineAuthDead(EngineRejected):
    """The candidate's CLI login cannot authenticate any more (expired, past its time limit).

    Not a per-model refusal: every role on that login fails the same way until a human renews it.
    No effect happened, so the wake falls through; the router blocks the candidate for a bounded
    window so each wake does not re-select the dead login (measured 2026-12-25: 139 wakes).
    """


class EngineTimeout(Exception):
    """The engine ran past its bound; its effect is unknown.

    ``cut`` names the bound that ended the run (soft_deadline, idle_gap, tool_wait_grace, stall, hard_cap or
    first_output) and ``cut_at`` is the UTC epoch second of the decision, so the work record can
    tell a cut from a clean finish. ``detail`` carries the state that decided the cut (for
    example whether a live child or a job wait deferred it), so a hard-cap cut can be told
    from one held open by a child.
    """

    def __init__(self, message: str = "", *, cut: str | None = None, cut_at: float | None = None,
                 detail: dict | None = None):
        super().__init__(message)
        self.cut, self.cut_at, self.detail = cut, cut_at, detail
