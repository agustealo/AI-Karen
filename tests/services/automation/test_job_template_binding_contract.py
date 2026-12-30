"""Dependency-light proof of the portable binding declaration boundary.

These tests also run under the normal Automation Authority pytest gate; the
standard-library runner can exercise the real Pydantic contracts locally
without loading the runtime or database dependencies.
"""
from __future__ import annotations

import copy
import unittest

from ai_karen_engine.services.automation.job_bindings import MAX_STEP_INPUTS, normalize_step_inputs
from ai_karen_engine.services.automation.job_templates import (
    JobTemplateInvalid,
    JobTemplateUnsafeContent,
    JobTemplateUnsupportedVersion,
    build_job_template_document,
    job_record_step_to_template_step,
    parse_job_template_document,
    render_template_to_job_request,
)


_BINDINGS = [
    {"name": "answer", "type": "string", "source": {"step": 0, "field": "answer"}, "required": True},
    {"name": "sources", "type": "array", "source": {"step": 0, "field": "sources"}, "required": False},
    {"name": "citations", "type": "array", "source": {"step": 0, "field": "citations"}, "required": True},
    {"name": "rank", "type": "number", "source": {"step": 0, "field": "structured", "path": "rank"}, "required": False},
]


def _document(version=2):
    return {
        "kind": "karen.job-template", "apiVersion": version,
        "name": "Briefing", "description": "Research then write", "trigger": "0 7 * * *",
        "steps": [{"task": "Research"}, {"task": "Write", "inputs": copy.deepcopy(_BINDINGS)}],
    }


class JobTemplateBindingContractTests(unittest.TestCase):
    def test_v2_preserves_every_binding_and_does_not_transport_execution_authority(self):
        document = _document()
        result = render_template_to_job_request(parse_job_template_document(document), {
            "Research": "local-r", "Write": "local-w",
        })
        self.assertEqual(result["trigger"], "Manual Run")
        self.assertEqual(result["tasks"][0], {"task_id": "local-r", "instructions": ""})
        self.assertEqual(result["tasks"][1]["task_id"], "local-w")
        self.assertEqual(result["tasks"][1]["inputs"], _BINDINGS)
        contracts = [{"schema": {"type": "object", "properties": {"rank": {"type": "integer"}}}}]
        self.assertEqual(normalize_step_inputs(
            result["tasks"][1]["inputs"], step_index=1, step_contracts=contracts,
        ), _BINDINGS)

    def test_v1_import_requires_absence_of_binding_field(self):
        for inputs in (_BINDINGS, [], None):
            with self.subTest(inputs=inputs):
                doc = _document(1)
                doc["steps"][1]["inputs"] = inputs
                with self.assertRaises(JobTemplateInvalid):
                    parse_job_template_document(doc)
        doc = _document(1)
        del doc["steps"][1]["inputs"]
        parsed = parse_job_template_document(doc)
        self.assertEqual(parsed.apiVersion, 1)
        self.assertNotIn("inputs", render_template_to_job_request(
            parsed, {"Research": "r", "Write": "w"},
        )["tasks"][1])

    def test_export_selects_v2_only_for_bound_workflow_and_reuses_closed_declarations(self):
        first = job_record_step_to_template_step(
            {"task_id": "private-id", "last_results": ["not portable"]},
            primary_name="Research", alternate_name=None,
        )
        second = job_record_step_to_template_step(
            {"task_id": "private-writer", "inputs": _BINDINGS,
             "last_results": [{"answer": "private result"}]},
            primary_name="Write", alternate_name=None,
        )
        args = dict(name="Briefing", description="Research and write", trigger="Manual Run", exported_at="now")
        unbound = build_job_template_document(steps=[first], **args)
        self.assertEqual(unbound["apiVersion"], 1)
        self.assertNotIn("inputs", unbound["steps"][0])
        bound = build_job_template_document(steps=[first, second], **args)
        self.assertEqual(bound["apiVersion"], 2)
        self.assertEqual(bound["steps"][1]["inputs"], _BINDINGS)
        self.assertNotIn("last_results", str(bound))
        self.assertNotIn("private-id", str(bound))
        self.assertNotIn("private result", str(bound))
        self.assertEqual(parse_job_template_document(bound).model_dump(exclude_none=True), bound)

    def test_invalid_version_is_rejected_before_schema(self):
        for version in (0, 3, True, 2.0, "2", None, [], {}):
            with self.subTest(version=version), self.assertRaises(JobTemplateUnsupportedVersion):
                parse_job_template_document(_document(version))

    def test_closed_binding_schema_rejects_values_receipts_and_foreign_keys(self):
        for extra in ({"value": "private source"}, {"sha256": "receipt"}, {"task_id": "foreign-id"}):
            doc = _document()
            doc["steps"][1]["inputs"][0].update(extra)
            with self.subTest(extra=extra), self.assertRaises(JobTemplateInvalid):
                parse_job_template_document(doc)

    def test_secret_shaped_nested_key_is_rejected(self):
        doc = _document()
        doc["steps"][1]["inputs"][0]["source"]["api_key"] = "not a credential"
        with self.assertRaises(JobTemplateUnsafeContent):
            parse_job_template_document(doc)

    def test_binding_list_limit_and_strict_scalar_types(self):
        doc = _document()
        doc["steps"][1]["inputs"] = [_BINDINGS[0]] * (MAX_STEP_INPUTS + 1)
        with self.assertRaises(JobTemplateInvalid):
            parse_job_template_document(doc)
        for key, value in (("required", "false"), ("type", "untyped")):
            doc = _document()
            doc["steps"][1]["inputs"][0][key] = value
            with self.subTest(key=key), self.assertRaises(JobTemplateInvalid):
                parse_job_template_document(doc)
        doc = _document()
        doc["steps"][1]["inputs"][0]["source"]["step"] = True
        with self.assertRaises(JobTemplateInvalid):
            parse_job_template_document(doc)

    def test_malformed_stored_bindings_are_not_silently_dropped(self):
        for raw in ({}, "", "invalid", [{"name": "x", "value": "private"}]):
            with self.subTest(raw=raw), self.assertRaises(JobTemplateInvalid) as exc:
                job_record_step_to_template_step({"inputs": raw}, primary_name="Write", alternate_name=None)
            self.assertNotIn("private", str(exc.exception))


if __name__ == "__main__":
    unittest.main()
