"""Focused, provider-independent workspace preference state regressions."""
import unittest

from ai_karen_engine.services.workspace_model_preferences import (
    WORKSPACE_MODEL_SETTINGS_KEY as KEY,
    WorkspacePreferenceConflict,
    WorkspacePreferenceStateError,
    extract_workspace_model_settings,
    patch_workspace_model_settings,
    preserve_workspace_model_settings,
    workspace_model_preference,
)


class WorkspaceModelPreferenceTests(unittest.TestCase):
    def test_legacy_valid_pair_and_inheritance_reset(self):
        original = {"features": ["chat"], KEY: {
            "provider": "local", "model": "m", "provider_models": {"local": "m"},
            "last_selected_model": "m", "chat_response_mode": "auto",
        }}
        read = extract_workspace_model_settings(original)
        self.assertEqual(workspace_model_preference(read)["mode"], "custom")
        self.assertEqual(workspace_model_preference(read)["revision"], 0)
        cleared = patch_workspace_model_settings(
            original, {"provider": None, "model": None}, expected_revision=0,
        )
        result = extract_workspace_model_settings(cleared)
        self.assertEqual(workspace_model_preference(result), {
            "role": "conversation", "revision": 1, "mode": "inherit",
            "model_selection": {"provider": None, "model": None}, "runtime_authorized": False,
        })
        self.assertNotIn("provider", result)
        self.assertNotIn("model", result)
        self.assertNotIn("last_selected_model", result)
        self.assertEqual(result["provider_models"], {"local": "m"})
        self.assertEqual(result["chat_response_mode"], "auto")
        self.assertEqual(cleared["features"], ["chat"])
        self.assertEqual(original[KEY]["model"], "m")

    def test_incoherent_legacy_pair_is_invalid_not_inherited_or_executable(self):
        for block in (
            {"provider": "a"}, {"model": "m"},
            {"provider": "a", "model": "m", "provider_models": {"b": "m"}},
            {"provider": "a", "model": "AUTO", "provider_models": {"a": "AUTO"}},
            {"provider": "a", "model": "m ", "provider_models": {"a": "m "}},
        ):
            with self.subTest(block=block):
                read = extract_workspace_model_settings({KEY: block})
                self.assertNotIn("provider", read)
                self.assertNotIn("model", read)
                self.assertEqual(workspace_model_preference(read)["mode"], "invalid")

    def test_atomic_replacement_and_replay(self):
        original = {KEY: {"provider_models": {"old": "old-model"}}}
        update = {"provider": "local", "model": "model"}
        saved = patch_workspace_model_settings(original, update, expected_revision=0)
        self.assertEqual(saved[KEY]["provider_models"], {"old": "old-model", "local": "model"})
        self.assertEqual(saved[KEY]["last_selected_model"], "model")
        with self.assertRaises(WorkspacePreferenceConflict):
            patch_workspace_model_settings(saved, update, expected_revision=0)
        changed = patch_workspace_model_settings(saved, {"chat_response_mode": "auto"}, expected_revision=1)
        self.assertEqual(workspace_model_preference(extract_workspace_model_settings(changed))["revision"], 2)
        self.assertEqual(changed[KEY]["model"], "model")
        with self.assertRaises(WorkspacePreferenceConflict):
            patch_workspace_model_settings(changed, {"provider": None, "model": None}, expected_revision=1)

    def test_invalid_revision_cannot_be_overwritten(self):
        for revision in (None, True, -1, "0", 0.5, 2**53):
            with self.subTest(revision=revision):
                original = {KEY: {"revision": revision}}
                with self.assertRaises(WorkspacePreferenceStateError):
                    extract_workspace_model_settings(original)
                with self.assertRaises(WorkspacePreferenceStateError):
                    patch_workspace_model_settings(original, {"chat_response_mode": "auto"}, expected_revision=0)

    def test_no_partial_or_arbitrary_fields_in_mutation(self):
        for update in (
            {"provider": "a"}, {"model": "m"}, {"provider": None, "model": "m"},
            {"provider": "a", "model": "AUTO"}, {"provider": "a", "model": 1},
            {"provider_models": {"a": "m"}}, {"revision": 0}, {"api_key": "credential"},
            {"provider": "api_key", "model": "m"}, {"chat_response_mode": 2},
            {"chat_response_mode": "unknown"}, {},
        ):
            with self.subTest(update=update), self.assertRaises(ValueError):
                patch_workspace_model_settings({}, update, expected_revision=0)

    def test_generic_metadata_replacement_preserves_reserved_block(self):
        stored = patch_workspace_model_settings({}, {"provider": "a", "model": "m"}, expected_revision=0)
        replacement = preserve_workspace_model_settings(stored, {"features": ["chat"]})
        self.assertEqual(replacement[KEY], stored[KEY])
        self.assertEqual(replacement["features"], ["chat"])
        with self.assertRaises(ValueError):
            preserve_workspace_model_settings(stored, {KEY: {}})
