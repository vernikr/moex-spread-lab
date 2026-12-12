"""Pure epoch and proof-profile routing helper tests."""

from __future__ import annotations

import unittest

from moex_spread_lab.web import routes_proof


class RouteValidationHelpersTests(unittest.TestCase):
    def test_epoch_and_profile_routing_helpers_are_pure(self) -> None:
        selection = {"dataset_epoch": "current", "scope": "single", "lookback": 20}
        original = selection.copy()
        valid = routes_proof._check_epoch("/api/proof/plateau", selection, "current")
        self.assertTrue(valid.valid)
        self.assertEqual(valid.server_epoch, "current")
        self.assertIsNone(valid.error)
        self.assertEqual(selection, original)

        mismatch = routes_proof._check_epoch("/api/proof/plateau", selection, "server")
        self.assertFalse(mismatch.valid)
        self.assertEqual(mismatch.server_epoch, "server")
        self.assertEqual(selection, original)
        invalid = routes_proof._check_epoch("/api/proof/run", [], None)
        self.assertEqual(invalid.error, "выбор должен быть объектом")

        profile_selection = {"scope": "single", "lookback": 20}
        route = routes_proof._profile_reader("/api/proof/plateau", profile_selection)
        self.assertFalse(route.windows)
        self.assertIs(route.reader, routes_proof.single_plateau)
        self.assertEqual(route.endpoint, "/api/proof/plateau#single")
        self.assertEqual(route.selection, {"lookback": 20})
        self.assertEqual(profile_selection, {"scope": "single", "lookback": 20})

        window_selection = {"scope": "single", "lookback": 20}
        windows = routes_proof._profile_reader("/api/proof/windows", window_selection)
        self.assertTrue(windows.windows)
        self.assertIs(windows.reader, routes_proof.window_summaries)
        self.assertEqual(windows.endpoint, "/api/proof/windows")
        self.assertEqual(windows.selection, window_selection)
        self.assertIsNot(windows.selection, window_selection)


if __name__ == "__main__":
    unittest.main()
