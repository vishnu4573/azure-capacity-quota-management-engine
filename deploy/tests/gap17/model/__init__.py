"""Executable reference model of the GAP-17 design (docs/design/gap17_cpo_drfloor_preregistration_design.md).

This is NOT the kopf controller. It is a small, dependency-free model of the design's normative rules (state
machine §5, sharingProfile RMW §7.3, concurrency §7.4, retries §7.5, validation §8.1, identities §6.3). The
GAP-17 test suite pins those rules against it. When the real controller lands, its pure-logic core should
satisfy the same tests (swap the imports, keep the assertions). Azure is reached only through the Protocol
ports in ``arm.py`` and ``rbac.py``; tests supply fakes, so no network call is possible.
"""
