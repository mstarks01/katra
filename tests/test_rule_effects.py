"""Each rule says what an answer about a fact it reads informs (#2029 package 8)."""

from __future__ import annotations

import pytest

from katra.frameworks import PACKAGES


@pytest.mark.parametrize("name", sorted(PACKAGES))
def test_every_rule_of_every_package_has_an_effect_unlike_its_question(name):
    for rule in PACKAGES[name].rules:
        assert rule.effect.startswith("Informs "), rule.rule_id
        assert rule.effect != rule.question
