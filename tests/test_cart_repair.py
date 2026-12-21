from itertools import product
import unittest

from backend.app.cart_repair import Candidate, minimum_change_basket
from backend.app.errors import CommerceError


class MinimumChangeTests(unittest.TestCase):
    def test_rebuild_omits_retention_but_still_honors_fixed_lines(self):
        candidates = [Candidate("a", 7, 3), Candidate("b", 4, 0), Candidate("c", 6, 0)]
        current = {"a": 1, "c": 1}
        fixed = {"c": 1}
        repaired = minimum_change_basket(candidates, current, 2, 15, fixed=fixed)
        rebuilt = minimum_change_basket(candidates, current, 2, 15, fixed=fixed, minimize_changes=False)
        self.assertEqual(repaired, {"a": 1, "c": 1})
        self.assertEqual(rebuilt, {"b": 1, "c": 1})

    def test_matches_exhaustive_basket_search(self):
        candidates = [
            Candidate("a", 7, 3), Candidate("b", 4, 1),
            Candidate("c", 3, 2), Candidate("d", 6, 0),
        ]
        cases = [
            ({"a": 1, "b": 1}, 2, 10, None, None),
            ({"a": 1, "b": 1}, 3, 13, {"b": 2}, None),
            ({"a": 2, "b": 1}, 3, 16, {"a": 0, "b": 1}, {"c": 2, "d": 2}),
            ({"removed": 1, "b": 1}, 2, 12, None, None),
            ({"a": 1, "b": 1}, 2, 9, {"a": 2}, None),
            ({}, 0, 10, None, None),
        ]
        for current, quantity, budget, fixed, replacements in cases:
            with self.subTest(current=current, quantity=quantity, budget=budget, fixed=fixed):
                def score(counts):
                    return (
                        sum(abs(current.get(key, 0) - counts.get(key, 0)) for key in current.keys() | counts.keys()),
                        sum(item.preference_penalty * counts.get(item.dish_id, 0) for item in candidates),
                        sum(item.price * counts.get(item.dish_id, 0) for item in candidates),
                    )

                feasible = []
                for units in product(range(quantity + 1), repeat=len(candidates)):
                    if sum(units) != quantity:
                        continue
                    basket = {item.dish_id: count for item, count in zip(candidates, units)}
                    if fixed and any(basket.get(dish, 0) != count for dish, count in fixed.items()):
                        continue
                    if replacements is not None and not any(basket[dish] >= count for dish, count in replacements.items()):
                        continue
                    if score(basket)[2] <= budget:
                        feasible.append(basket)

                if feasible:
                    chosen = minimum_change_basket(
                        candidates, current, quantity, budget, fixed=fixed, replacements=replacements,
                    )
                    self.assertEqual(score(chosen), min(map(score, feasible)))
                    self.assertEqual(sum(chosen.values()), quantity)
                    if fixed:
                        self.assertTrue(all(chosen.get(dish, 0) == count for dish, count in fixed.items()))
                    if replacements is not None:
                        self.assertTrue(any(chosen.get(dish, 0) >= count for dish, count in replacements.items()))
                else:
                    with self.assertRaises(CommerceError) as failure:
                        minimum_change_basket(
                            candidates, current, quantity, budget, fixed=fixed, replacements=replacements,
                        )
                    self.assertEqual(failure.exception.code, "REPAIR_INFEASIBLE")
