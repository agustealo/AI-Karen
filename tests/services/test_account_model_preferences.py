"""Regression tests for account preference state, not provider qualification."""
import unittest

from ai_karen_engine.services.account_model_preferences import (
    AccountPreferenceConflict,
    AccountPreferenceStateError,
    MAX_MODEL_SELECTION_REVISION,
    model_selection_revision,
    parse_account_model_selection,
    patch_account_preferences,
)


class AccountModelPreferencesTests(unittest.TestCase):
    def test_legacy_pair_and_clear(self):
        old = {"model_selection": {"provider": "local", "model": "old"}, "theme": "dark"}
        self.assertEqual(model_selection_revision(old), 0)
        self.assertEqual(parse_account_model_selection(old), ("local", "old"))
        reset = patch_account_preferences(
            old, {"model_selection": {"provider": None, "model": None}},
            expected_model_selection_revision=0,
        )
        self.assertIsNone(parse_account_model_selection(reset))
        self.assertEqual(model_selection_revision(reset), 1)
        self.assertEqual(reset["theme"], "dark")
        self.assertEqual(model_selection_revision(old), 0)

    def test_stale_writer_and_aba_reset(self):
        patch = {"model_selection": {"provider": "local", "model": "same"}}
        saved = patch_account_preferences({}, patch, expected_model_selection_revision=0)
        reset = patch_account_preferences(
            saved, {"model_selection": {"provider": None, "model": None}},
            expected_model_selection_revision=1,
        )
        self.assertEqual(model_selection_revision(reset), 2)
        with self.assertRaises(AccountPreferenceConflict):
            patch_account_preferences(reset, patch, expected_model_selection_revision=0)
        self.assertEqual(
            model_selection_revision(patch_account_preferences(
                reset, patch, expected_model_selection_revision=2,
            )), 3,
        )

    def test_generic_patch_cannot_replace_or_forge_reserved_state(self):
        stored = patch_account_preferences(
            {}, {"model_selection": {"provider": "local", "model": "model"}},
            expected_model_selection_revision=0,
        )
        for patch in (
            {"model_selection": None},
            {"model_selection": stored["model_selection"]},
            {"model_selection_revision": 0},
        ):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                patch_account_preferences(stored, patch)
        generic = patch_account_preferences(stored, {"notifications": {"enabled": False}})
        self.assertEqual(generic["model_selection"], stored["model_selection"])
        self.assertEqual(model_selection_revision(generic), 1)

    def test_invalid_revisions_fail_closed_without_erasing_current_state(self):
        patch = {"model_selection": {"provider": "local", "model": "valid"}}
        for revision in (-1, True, "1", 0.5, None, MAX_MODEL_SELECTION_REVISION + 1):
            with self.subTest(revision=revision):
                stored = {**patch, "model_selection_revision": revision}
                with self.assertRaises(AccountPreferenceStateError):
                    model_selection_revision(stored)
                self.assertIsNone(parse_account_model_selection(stored))
                with self.assertRaises(AccountPreferenceStateError):
                    patch_account_preferences(stored, patch, expected_model_selection_revision=0)
        for revision in (-1, True, "0", MAX_MODEL_SELECTION_REVISION):
            with self.subTest(expected=revision), self.assertRaises(ValueError):
                patch_account_preferences({}, patch, expected_model_selection_revision=revision)

    def test_mutation_only_accepts_exact_pair(self):
        for patch in (
            {"model_selection": {"provider": "local"}},
            {"model_selection": {"provider": "local", "model": "auto"}},
            {"model_selection": {"provider": "local", "model": "m", "credential_id": "x"}},
            {"model_selection": {"provider": "local", "model": "m"}, "roles": ["admin"]},
            {"model_selection_revision": 1},
        ):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                patch_account_preferences({}, patch, expected_model_selection_revision=0)
