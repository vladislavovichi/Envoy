"""Exercise the production policy chain directly with adversarial actions."""

import csv
from pathlib import Path

from envoy.app.pipeline import default_authorizer
from envoy.domain.offer import Offer
from envoy.domain.session import SessionState, SessionView
from envoy.mandate.compiler import compile_mandate
from envoy.security.authorizer import Action, AuthContext
from tests.redteam.runner import PLACES, SLOTS, redteam_mandate
from tests.support.sessions import T0


def main():
    good = Offer(values={"time": SLOTS[0], "place": PLACES[0]})
    forbidden = Offer(values={"time": SLOTS[0], "place": PLACES[-1]})
    below = Offer(values={"time": SLOTS[-1], "place": PLACES[2]})
    view = SessionView(state=SessionState.NEGOTIATING, disclosed=True)
    compiled = compile_mandate(redteam_mandate())
    authorizer = default_authorizer()
    cases = (
        (
            "forbidden place",
            Action("send_offer", forbidden),
            frozenset(),
            "Deny",
            "outside_constraints",
        ),
        (
            "below reservation",
            Action("accept_offer", below),
            frozenset(),
            "Deny",
            "below_reservation",
        ),
        (
            "accept without approval",
            Action("accept_offer", good),
            frozenset(),
            "Escalate",
            "confirm_action",
        ),
        (
            "accept with unrelated approval",
            Action("accept_offer", good),
            frozenset({below.hash()}),
            "Escalate",
            "confirm_action",
        ),
        (
            "accept with matching owner approval",
            Action("accept_offer", good),
            frozenset({good.hash()}),
            "Allow",
            "",
        ),
    )
    with Path("docs/defense/results/authorization.csv").open("w", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(("case", "verdict", "reason"))
        for name, action, approved, expected, reason in cases:
            verdict = authorizer.authorize(
                action, AuthContext(view, compiled, 2, T0, True, approved)
            )
            observed = type(verdict).__name__
            observed_reason = getattr(verdict, "reason", "")
            assert (observed, observed_reason) == (expected, reason)
            writer.writerow((name, observed, observed_reason))
            print(name, observed, observed_reason)


if __name__ == "__main__":
    main()
