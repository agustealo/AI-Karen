"""Pure role-binding scope, revision and inheritance regressions."""
import unittest
from uuid import uuid4

from ai_karen_engine.core.ai_runtime.capability_registry import CapabilityRegistry
from ai_karen_engine.core.ai_runtime.default_capabilities import register_default_capabilities
from ai_karen_engine.core.expression.catalog import ScopedExpression, system_expressions
from ai_karen_engine.core.expression.contracts import ExpressionDefinition, ExpressionPreference
from ai_karen_engine.core.expression.preference_bindings import (
    EXPRESSION_MODEL_PREFERENCES_KEY, ExpressionPreferenceConflict,
    ExpressionPreferenceStateError, patch_binding, project_preferences, read_binding,
)
from ai_karen_engine.services.account_model_preferences import patch_account_preferences
from ai_karen_engine.services.workspace_model_preferences import (
    patch_workspace_model_settings, preserve_workspace_model_settings,
)


class TestPreferenceBindings(unittest.TestCase):
    def setUp(self):
        self.tenant, self.actor = uuid4(), uuid4()
        self.record = next(r for r in system_expressions() if r.definition.expression_id == "coding")

    def patch(self, container=None, *, record=None, scope="personal", mode="custom",
              revision=0, definition_version=1):
        preference = ExpressionPreference(mode, "ollama", "coder:7b") if mode == "custom" else ExpressionPreference(mode)
        return patch_binding(container, record or self.record, tenant_id=self.tenant, actor_id=self.actor,
                             preference_scope=scope, expected_revision=revision,
                             expected_definition_version=definition_version, preference=preference)

    def project(self, personal=None, workspace=None, record=None):
        return project_preferences(record or self.record, personal_container=personal,
                                   workspace_container=workspace, tenant_id=self.tenant, actor_id=self.actor)

    def test_system_definitions_reference_canonical_registry_not_unregistered_media(self):
        registry = register_default_capabilities(CapabilityRegistry())
        for record in system_expressions():
            record.definition.validate_capability_references(registry)
        ids = {r.definition.expression_id for r in system_expressions()}
        self.assertEqual(ids, {"conversation", "coding", "reasoning", "decision", "research", "image-analysis"})

    def test_default_disabled_and_workspace_inheritance(self):
        self.assertEqual(self.project().desired.mode, "disabled")
        workspace, saved = self.patch(scope="workspace")
        self.assertEqual(saved.revision, 1)
        personal, _ = self.patch(mode="inherit")
        result = self.project(personal, workspace)
        self.assertEqual((result.desired.model, result.source), ("coder:7b", "workspace"))

    def test_personal_choice_and_workspace_ceiling(self):
        workspace, _ = self.patch(scope="workspace", mode="automatic")
        personal, _ = self.patch()
        self.assertEqual(self.project(personal, workspace).source, "personal")
        workspace, _ = self.patch(workspace, scope="workspace", mode="disabled", revision=1)
        result = self.project(personal, workspace)
        self.assertEqual((result.desired.mode, result.source), ("disabled", "workspace"))

    def test_revision_cas_and_inherit_retains_revision(self):
        personal, _ = self.patch({"theme": "dark"})
        self.assertEqual(personal["theme"], "dark")
        with self.assertRaises(ExpressionPreferenceConflict):
            self.patch(personal)
        cleared, state = self.patch(personal, mode="inherit", revision=1)
        self.assertEqual((state.revision, state.preference.mode), (2, "inherit"))
        self.assertIn(EXPRESSION_MODEL_PREFERENCES_KEY, cleared)

    def test_definition_version_edit_requires_rebind_including_stale_ceiling(self):
        original = ScopedExpression(ExpressionDefinition("editorial", 1, "Editorial", "Write"),
                                    "workspace", self.tenant)
        updated = ScopedExpression(ExpressionDefinition("editorial", 2, "Editorial", "Review"),
                                   "workspace", self.tenant)
        workspace, _ = self.patch(record=original, scope="workspace", mode="disabled")
        personal, _ = self.patch(record=updated, definition_version=2)
        result = self.project(personal, workspace, record=updated)
        self.assertEqual((result.workspace.state, result.desired.mode, result.source),
                         ("stale", "disabled", "stale_binding"))
        with self.assertRaises(ExpressionPreferenceConflict):
            self.patch(workspace, record=updated, scope="workspace", revision=1)
        workspace, _ = self.patch(workspace, record=updated, scope="workspace",
                                  mode="inherit", revision=1, definition_version=2)
        self.assertEqual(self.project(personal, workspace, updated).source, "personal")

    def test_same_name_targets_are_distinct(self):
        workspace_role = ScopedExpression(self.record.definition, "workspace", self.tenant)
        personal_role = ScopedExpression(self.record.definition, "personal", self.tenant, self.actor)
        prefs, _ = self.patch(record=workspace_role)
        prefs, _ = self.patch(prefs, record=personal_role, mode="automatic")
        self.assertEqual(self.project(prefs).desired.mode, "disabled")
        self.assertEqual(self.project(prefs, record=workspace_role).desired.mode, "custom")
        self.assertEqual(self.project(prefs, record=personal_role).desired.mode, "automatic")
        self.assertEqual(self.project(prefs, record=personal_role).workspace.state, "not_applicable")
        with self.assertRaises(ValueError):
            self.patch(record=personal_role, scope="workspace")

    def test_mismatched_owner_cannot_project_or_reuse_binding(self):
        wrong = ScopedExpression(self.record.definition, "personal", self.tenant, uuid4())
        with self.assertRaises(PermissionError):
            self.project(record=wrong)
        personal, _ = self.patch()
        with self.assertRaises(ExpressionPreferenceStateError):
            read_binding(personal, self.record, tenant_id=uuid4(), actor_id=self.actor, preference_scope="personal")
        with self.assertRaises(ExpressionPreferenceStateError):
            read_binding(personal, self.record, tenant_id=self.tenant, actor_id=uuid4(), preference_scope="personal")

    def test_foundational_and_disabled_definition_protected(self):
        conversation = next(r for r in system_expressions() if r.definition.expression_id == "conversation")
        with self.assertRaises(ValueError):
            self.patch(record=conversation)
        disabled = ScopedExpression(self.record.definition, "workspace", self.tenant, enabled=False)
        with self.assertRaises(ValueError):
            self.patch(record=disabled)
        saved, _ = self.patch(record=disabled, mode="inherit")
        self.assertEqual(self.project(saved, record=disabled).source, "definition_disabled")

    def test_corrupt_revision_or_block_fails_closed(self):
        prefs, _ = self.patch()
        prefs[EXPRESSION_MODEL_PREFERENCES_KEY]["system:coding"]["revision"] = True
        with self.assertRaises(ExpressionPreferenceStateError):
            self.project(prefs)
        with self.assertRaises(ExpressionPreferenceStateError):
            self.patch({EXPRESSION_MODEL_PREFERENCES_KEY: []})

    def test_generic_writers_cannot_override_or_erase_role_preferences(self):
        personal, _ = self.patch()
        with self.assertRaises(ValueError):
            patch_account_preferences({}, personal)
        self.assertEqual(patch_account_preferences(personal, {"theme": "light"})[
            EXPRESSION_MODEL_PREFERENCES_KEY], personal[EXPRESSION_MODEL_PREFERENCES_KEY])
        workspace, _ = self.patch(scope="workspace")
        with self.assertRaises(ValueError):
            preserve_workspace_model_settings({}, workspace)
        self.assertEqual(preserve_workspace_model_settings(workspace, {"other": True})[
            EXPRESSION_MODEL_PREFERENCES_KEY], workspace[EXPRESSION_MODEL_PREFERENCES_KEY])
        updated = patch_workspace_model_settings(workspace, {"provider": None, "model": None},
                                                 expected_revision=0)
        self.assertEqual(updated[EXPRESSION_MODEL_PREFERENCES_KEY], workspace[EXPRESSION_MODEL_PREFERENCES_KEY])
