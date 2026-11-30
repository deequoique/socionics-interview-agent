"""Bayesian shadow posterior: hand-computed cases (AC1).

See ``.trellis/tasks/09-20-bayes-shadow-posterior/prd.md`` AC1 and
``design.md`` SS1 for the model this exercises.
"""

from __future__ import annotations

import unittest

from socionics_agent.interview.bayes import BayesParams, ConfusionModel, posterior
from socionics_agent.interview.observations import ElementObservation, SubstitutionHint


_CONFUSION = ConfusionModel.load()


def _obs(
    *,
    element: str,
    attitude: str,
    dimension_marker: str,
    confidence: float = 0.8,
    source_kind: str = "event_fact",
    observation_id: str = "obs_1",
    confirmation_id: str | None = "conf_1",
    anchor_turn_id: str | None = None,
    probe_item_id: str | None = None,
) -> ElementObservation:
    return ElementObservation(
        observation_id=observation_id,
        confirmation_id=confirmation_id,
        element=element,
        attitude=attitude,
        dimension_marker=dimension_marker,
        evidence_span="示例证据",
        confidence=confidence,
        source_kind=source_kind,
        probe_item_id=probe_item_id,
        extraction_version="test.v1",
        anchor_turn_id=anchor_turn_id,
    )


class ConfusionModelTests(unittest.TestCase):
    def test_load_normalizes_rows_to_probabilities(self) -> None:
        model = ConfusionModel.load()
        for block, row in model.attitude_given_block.items():
            self.assertAlmostEqual(sum(row.values()), 1.0, places=9, msg=block)
        for level, row in model.dimension_given_level.items():
            self.assertAlmostEqual(sum(row.values()), 1.0, places=9, msg=level)
        self.assertAlmostEqual(sum(model.hint_given_block.values()), 1.0, places=9)
        self.assertEqual(model.status, "theory_prior_uncalibrated")


class PosteriorTests(unittest.TestCase):
    def test_sums_to_one(self) -> None:
        params = BayesParams(confusion=_CONFUSION)
        result = posterior((_obs(element="Se", attitude="acted_with", dimension_marker="situational_adaptation"),), (), params)
        self.assertAlmostEqual(sum(result.probabilities.values()), 1.0, places=9)
        self.assertEqual(len(result.probabilities), 16)

    def test_no_evidence_is_uniform(self) -> None:
        params = BayesParams(confusion=_CONFUSION)
        result = posterior((), (), params)
        probs = set(round(p, 9) for p in result.probabilities.values())
        self.assertEqual(probs, {round(1 / 16, 9)})
        self.assertAlmostEqual(result.entropy, 4.0, places=6)
        self.assertEqual(result.margin, 0.0)

    def test_single_observation_favours_leading_creative_over_vulnerable_suggestive(self) -> None:
        """A single 'Se acted_with situational_adaptation' observation should raise the
        posterior of types with Se in leading/creative above types with Se in
        vulnerable/suggestive, by the ratio implied by the confusion table."""

        from socionics_agent import model_a

        params = BayesParams(confusion=_CONFUSION)
        result = posterior(
            (_obs(element="Se", attitude="acted_with", dimension_marker="situational_adaptation"),), (), params,
        )
        leading_creative_types = [
            t for t in result.probabilities
            if model_a.position_of(t, "Se") in ("leading", "creative")
        ]
        vulnerable_suggestive_types = [
            t for t in result.probabilities
            if model_a.position_of(t, "Se") in ("vulnerable", "suggestive")
        ]
        self.assertTrue(leading_creative_types)
        self.assertTrue(vulnerable_suggestive_types)
        min_strong = min(result.probabilities[t] for t in leading_creative_types)
        max_weak = max(result.probabilities[t] for t in vulnerable_suggestive_types)
        self.assertGreater(min_strong, max_weak)

    def test_tau_is_monotonic_in_entropy(self) -> None:
        obs = (
            _obs(element="Se", attitude="acted_with", dimension_marker="situational_adaptation", observation_id="a"),
            _obs(element="Fi", attitude="avoided", dimension_marker="precedent_only", observation_id="b", confirmation_id="conf_2"),
        )
        low_tau = posterior(obs, (), BayesParams(confusion=_CONFUSION, tau=0.2))
        high_tau = posterior(obs, (), BayesParams(confusion=_CONFUSION, tau=1.0))
        self.assertGreater(low_tau.entropy, high_tau.entropy)

    def test_reflective_observation_weighted_less_than_event_fact(self) -> None:
        event_obs = _obs(element="Se", attitude="acted_with", dimension_marker="situational_adaptation")
        reflective_obs = _obs(
            element="Se",
            attitude="acted_with",
            dimension_marker="situational_adaptation",
            source_kind="reflective_probe",
            confirmation_id=None,
            anchor_turn_id="turn_1",
            probe_item_id="probe_1",
        )
        params = BayesParams(confusion=_CONFUSION)
        event_result = posterior((event_obs,), (), params)
        reflective_result = posterior((reflective_obs,), (), params)
        # Same content, weaker weight: the reflective posterior should move
        # less from uniform than the event one (lower entropy reduction).
        self.assertGreater(reflective_result.entropy, event_result.entropy)

    def test_substitution_hint_favours_weak_positions(self) -> None:
        from socionics_agent import model_a

        params = BayesParams(confusion=_CONFUSION)
        hint = SubstitutionHint(
            hint_id="hint_1",
            probe_item_id="probe_1",
            element="Fi",
            observed_elements=("Te",),
            turn_id="turn_1",
        )
        result = posterior((), (hint,), params)
        weak_types = [t for t in result.probabilities if model_a.position_of(t, "Fi") in ("role", "vulnerable", "suggestive", "mobilising")]
        strong_types = [t for t in result.probabilities if model_a.position_of(t, "Fi") in ("leading", "creative", "ignoring", "demonstrative")]
        avg_weak = sum(result.probabilities[t] for t in weak_types) / len(weak_types)
        avg_strong = sum(result.probabilities[t] for t in strong_types) / len(strong_types)
        self.assertGreater(avg_weak, avg_strong)

    def test_quasi_identical_pair_separated_by_observation(self) -> None:
        """ILI and LII share the same strong/weak position *set* (quasi-identical);
        an observation on an element whose position differs between them must
        still separate their posteriors."""

        from socionics_agent import model_a

        self.assertEqual(model_a.position_of("LII", "Ti"), "leading")
        self.assertEqual(model_a.position_of("ILI", "Ti"), "demonstrative")
        params = BayesParams(confusion=_CONFUSION)
        result = posterior(
            (_obs(element="Ti", attitude="acted_with", dimension_marker="temporal_framing"),), (), params,
        )
        self.assertGreater(result.probabilities["LII"], result.probabilities["ILI"])

    def test_params_digest_changes_with_tau(self) -> None:
        params_a = BayesParams(confusion=_CONFUSION, tau=0.5)
        params_b = BayesParams(confusion=_CONFUSION, tau=0.9)
        self.assertNotEqual(params_a.digest(), params_b.digest())


if __name__ == "__main__":
    unittest.main()
