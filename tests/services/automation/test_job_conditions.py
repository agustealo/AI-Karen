import importlib.util
import pathlib
import unittest

# Load the pure condition contract without initializing application services.
path = pathlib.Path(__file__).resolve().parents[3] / "src/ai_karen_engine/services/automation/job_conditions.py"
spec = importlib.util.spec_from_file_location("job_conditions", path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class JobConditionsTest(unittest.TestCase):
    def setUp(self):
        self.steps = [{}, {}, {}]
        self.contracts = [{"schema": {"required": ["ready"], "properties": {"ready": {"type": "boolean"}}}}, {}]
        self.condition = {"source_step": 0, "field": "ready", "equals": True}

    def test_verified_boolean_branches(self):
        self.assertEqual(module.validate_job_condition(self.condition, 1, self.steps, self.contracts), self.condition)
        self.assertTrue(module.condition_matches(self.condition, {0: {"ready": True}}))
        self.assertFalse(module.condition_matches(self.condition, {0: {"ready": False}}))

    def test_missing_and_coerced_evidence_fail_closed(self):
        for outputs in ({}, {0: {}}, {0: {"ready": 1}}, {0: {"ready": "true"}}):
            with self.assertRaises(ValueError):
                module.condition_matches(self.condition, outputs)

    def test_invalid_references_and_schema(self):
        for condition in (
            {**self.condition, "source_step": 1},
            {**self.condition, "source_step": -1},
            {**self.condition, "source_step": False},
            {**self.condition, "equals": "true"},
            {**self.condition, "field": "unknown"},
        ):
            with self.assertRaises(ValueError):
                module.validate_job_condition(condition, 1, self.steps, self.contracts)
        self.steps[0]["when"] = self.condition
        with self.assertRaises(ValueError):
            module.validate_job_condition(self.condition, 1, self.steps, self.contracts)
        self.steps[0].clear()
        self.contracts[0]["schema"]["required"] = []
        with self.assertRaises(ValueError):
            module.validate_job_condition(self.condition, 1, self.steps, self.contracts)


if __name__ == "__main__":
    unittest.main()
