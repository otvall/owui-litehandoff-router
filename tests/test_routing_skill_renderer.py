"""Exercise the authoring helper as a portable script and in-memory renderer."""

import json
from pathlib import Path
import runpy
import subprocess
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "docs/skills/routing-skill-authoring"
SCRIPT = SKILL / "scripts/render_routing_skill.py"
TEMPLATE = (SKILL / "references/routing-skill-template.md").read_text(encoding="utf-8")
render = runpy.run_path(str(SCRIPT))["render"]


def fields():
    return {
        "skill_name": "route-forecast-model-1",
        "routing_description": 'Прогноз: "продажи".\nНа основе ряда.',
        "agent_name": "Прогнозист",
        "agent_model_id": "forecast/model-1",
        "routing_criteria": "Нужно рассчитать прогноз по временному ряду.",
        "exclusion_criteria": "Объяснение общих терминов без расчёта прогноза вне профиля.",
        "expected_result": "Прогноз с допущениями.",
        "positive_examples": ["Рассчитай продажи на декабрь по приложенному ряду."],
        "negative_examples": ["Что такое сезонность?"],
    }


class RoutingSkillRendererTests(unittest.TestCase):
    def test_render_preserves_metadata_and_both_example_sets(self):
        result = render(fields(), TEMPLATE)
        # JSON-quoted scalar values must survive the real YAML parser used by OWUI.
        import yaml
        metadata = yaml.safe_load(result.split("---", 2)[1])
        self.assertEqual(metadata["description"], fields()["routing_description"])
        self.assertEqual(metadata["name"], "route-forecast-model-1")
        self.assertEqual(metadata, {"name": fields()["skill_name"],
                                    "description": fields()["routing_description"]})
        self.assertNotIn(fields()["agent_model_id"], result)
        for key in ("positive_examples", "negative_examples"):
            self.assertIn("- " + fields()[key][0], result)
        positive, negative = result.split("## Когда не выбирать этого агента", 1)
        self.assertIn(fields()["positive_examples"][0], positive)
        self.assertNotIn(fields()["negative_examples"][0], positive)
        self.assertIn(fields()["negative_examples"][0], negative)
        for key in ("routing_criteria", "exclusion_criteria", "expected_result"):
            self.assertIn(fields()[key], result)
        self.assertNotIn("{{", result)

    def test_canonical_names_cover_punctuation_fallback_and_length(self):
        def name(model_id, suggested="route-fallback"):
            values = {**fields(), "agent_model_id": model_id, "skill_name": suggested}
            return json.loads(render(values, TEMPLATE).splitlines()[1].removeprefix("name: "))

        self.assertEqual(name(" Forecast_Agent "), "route-forecast-agent")
        self.assertEqual(name("Прогноз"), "route-fallback")
        self.assertEqual(name("Model!" * 20), ("route-" + "model-" * 20)[:64].rstrip("-"))
        self.assertEqual(name("Forecast_Agent", "route-forecast-agent-2"), "route-forecast-agent-2")

    def test_agent_identity_stays_in_markdown_without_extra_yaml_fields(self):
        import yaml
        values = {**fields(), "agent_name": 'Агент: "Прогноз" \\ A', "agent_model_id": 'forecast/model:"1"'}
        result = render(values, TEMPLATE)
        metadata = yaml.safe_load(result.split("---", 2)[1])
        self.assertEqual(set(metadata), {"name", "description"})
        body = result.split("---", 2)[2]
        self.assertIn("# " + values["agent_name"], body)
        self.assertNotIn(values["agent_model_id"], body)

    def test_bundled_template_matches_canonical_template(self):
        canonical = ROOT / "docs/templates/routing-skill/SKILL.md"
        self.assertEqual(canonical.read_text(encoding="utf-8"), TEMPLATE)

    def test_shared_profile_contains_only_body(self):
        body = render(fields(), TEMPLATE, shared=True)
        self.assertTrue(body.startswith("# Прогнозист\n"))
        self.assertNotIn(fields()["routing_description"], body)
        self.assertEqual(body, render(fields(), TEMPLATE).split("\n---\n\n", 1)[1])

    def test_rejects_incomplete_or_malformed_inputs(self):
        cases = []
        for key in fields():
            incomplete = fields()
            del incomplete[key]
            cases.append(incomplete)
        for key, value in (
            ("positive_examples", []), ("negative_examples", [""]),
            ("negative_examples", "a string"), ("skill_name", "Invalid Name"),
            ("agent_model_id", "{{AGENT_MODEL_ID}}"), ("agent_name", "Name\n# Heading"),
            ("unknown_field", "typo"),
            ("other_route_criteria", "Old exclusions"), ("required_inputs", "Old inputs"),
            ("independent_task_scope", "Old assignment"), ("final_result_scope", "Old final role"),
        ):
            cases.append({**fields(), key: value})
        for case in cases:
            with self.subTest(case=case), self.assertRaises(ValueError):
                render(case, TEMPLATE)

    def test_rejects_incompatible_template(self):
        with self.assertRaises(ValueError):
            render(fields(), TEMPLATE.replace("{{EXPECTED_RESULT}}", "{{OTHER_FIELD}}"))

    def test_cli_uses_bundled_template_and_stdin(self):
        process = subprocess.run(
            [sys.executable, str(SCRIPT)], input=json.dumps(fields()),
            capture_output=True, text=True, cwd="/tmp",
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(process.stdout, render(fields(), TEMPLATE))

    def test_cli_invalid_fields_produce_no_partial_skill(self):
        process = subprocess.run(
            [sys.executable, str(SCRIPT)], input="{}", capture_output=True, text=True,
        )
        self.assertEqual(process.returncode, 2)
        self.assertEqual(process.stdout, "")
        self.assertIn("Missing fields:", process.stderr)
