import unittest

from socionics_agent import config
from socionics_agent.report.panel import slots
from tests.test_config import _env

_ALL_UNSET = dict(
    OPENAI_API_KEY=None, OPENAI_BASE_URL=None, SOCIONICS_PANEL_GEMINI_API_KEY=None, SOCIONICS_PANEL_GEMINI_BASE_URL=None,
    SOCIONICS_PANEL_CLAUDE_API_KEY=None, SOCIONICS_PANEL_CLAUDE_BASE_URL=None,
    SOCIONICS_SILICONFLOW_API_KEY=None,
)


def _env_with(**overrides):
    return _env(**{**_ALL_UNSET, **overrides})


class PanelConfigTests(unittest.TestCase):
    def test_keys_unset_by_default(self):
        with _env_with():
            self.assertIsNone(config.gemini_api_key())
            self.assertIsNone(config.anthropic_api_key())
            self.assertIsNone(config.gemini_base_url())
            self.assertIsNone(config.anthropic_base_url())

    def test_base_urls_never_fall_back_to_siliconflow(self):
        with _env_with(OPENAI_BASE_URL="https://api.siliconflow.cn/v1"):
            self.assertIsNone(config.gemini_base_url())
            self.assertIsNone(config.anthropic_base_url())
        with _env_with(OPENAI_BASE_URL="https://api.siliconflow.cn/v1",
                       SOCIONICS_PANEL_GEMINI_BASE_URL="https://g.example/v1",
                       SOCIONICS_PANEL_CLAUDE_BASE_URL="https://c.example/v1"):
            self.assertEqual(config.gemini_base_url(), "https://g.example/v1")
            self.assertEqual(config.anthropic_base_url(), "https://c.example/v1")

    def test_base_urls_inherit_openai_base_url_and_strip_responses(self):
        with _env_with(OPENAI_BASE_URL="https://relay.example/v1/responses"):
            self.assertEqual(config.gemini_base_url(), "https://relay.example/v1")
            self.assertEqual(config.anthropic_base_url(), "https://relay.example/v1")

    def test_override_wins_and_is_normalized(self):
        with _env_with(
            OPENAI_BASE_URL="https://relay.example/v1",
            SOCIONICS_PANEL_GEMINI_BASE_URL="https://g.example/v1/responses/",
            SOCIONICS_PANEL_CLAUDE_BASE_URL="https://a.example/v1/",
        ):
            self.assertEqual(config.gemini_base_url(), "https://g.example/v1")
            self.assertEqual(config.anthropic_base_url(), "https://a.example/v1")

    def test_blank_key_is_unset(self):
        with _env_with(SOCIONICS_PANEL_GEMINI_API_KEY="   "):
            self.assertIsNone(config.gemini_api_key())

    def test_describe_lists_and_masks_new_keys(self):
        with _env_with(SOCIONICS_PANEL_GEMINI_API_KEY="gem-secret-value", SOCIONICS_PANEL_CLAUDE_API_KEY="ant-secret-value"):
            rows = {row.name: row for row in config.describe()}
        for name, secret in (("SOCIONICS_PANEL_GEMINI_API_KEY", "gem-secret-value"), ("SOCIONICS_PANEL_CLAUDE_API_KEY", "ant-secret-value")):
            self.assertIn(name, rows)
            self.assertNotIn(secret, rows[name].value)
            self.assertTrue(rows[name].value)
        self.assertIn("SOCIONICS_PANEL_GEMINI_BASE_URL", rows)
        self.assertIn("SOCIONICS_PANEL_CLAUDE_BASE_URL", rows)


class AvailableSlotsTests(unittest.TestCase):
    def test_no_keys_means_no_slots(self):
        with _env_with():
            self.assertEqual(slots.available_slots(), [])

    def test_only_slots_with_keys(self):
        with _env_with(OPENAI_API_KEY="k1", SOCIONICS_PANEL_CLAUDE_API_KEY="k2"):
            self.assertEqual([s.vendor for s in slots.available_slots()], ["gpt", "claude"])
        with _env_with(SOCIONICS_PANEL_GEMINI_API_KEY="k3"):
            self.assertEqual([s.vendor for s in slots.available_slots()], ["gemini"])

    def test_official_sdk_variables_are_never_read(self):
        with _env_with(
            OPENAI_BASE_URL="https://relay.example/v1",
            ANTHROPIC_API_KEY="official-ant", ANTHROPIC_BASE_URL="https://api.anthropic.com",
            GEMINI_API_KEY="official-gem", GEMINI_BASE_URL="https://generativelanguage.googleapis.com",
        ):
            vendors = [s.vendor for s in slots.available_slots()]
            self.assertNotIn("claude", vendors)
            self.assertNotIn("gemini", vendors)
            self.assertIsNone(config.gemini_api_key())
            self.assertIsNone(config.anthropic_api_key())
            self.assertEqual(config.gemini_base_url(), "https://relay.example/v1")
            self.assertEqual(config.anthropic_base_url(), "https://relay.example/v1")

    def test_slot_constants(self):
        by_vendor = {s.vendor: s for s in slots.ALL_SLOTS}
        self.assertEqual(by_vendor["gpt"].model, "gpt-6.1-sol")
        self.assertEqual(by_vendor["gpt"].mode, "chat_json_schema")
        self.assertEqual(by_vendor["claude"].model, "claude-sonnet-4-6")
        self.assertEqual(by_vendor["claude"].mode, "chat_auto_tool")
        self.assertEqual(by_vendor["gemini"].model, "gemini-3.8-flash")
        self.assertEqual(by_vendor["gemini"].mode, "chat_forced_tool")

    def test_slot_base_url_resolution(self):
        with _env_with(OPENAI_BASE_URL="https://relay.example/v1", SOCIONICS_PANEL_GEMINI_API_KEY="k"):
            by_vendor = {s.vendor: s for s in slots.ALL_SLOTS}
            self.assertEqual(by_vendor["gemini"].base_url(), "https://relay.example/v1")
            self.assertEqual(by_vendor["gpt"].base_url(), "https://relay.example/v1")

    def test_gpt_reasoning_effort_follows_report_stage(self):
        with _env_with(SOCIONICS_REPORT_REASONING_EFFORT="high"):
            self.assertEqual(slots.GPT_SLOT.reasoning_effort(), "high")
        self.assertIsNone(slots.GEMINI_SLOT.reasoning_effort())


class SiliconFlowPanelTests(unittest.TestCase):
    def test_key_accessor_masked_in_describe(self):
        with _env_with(SOCIONICS_SILICONFLOW_API_KEY="sf-secret-value"):
            self.assertEqual(config.siliconflow_api_key(), "sf-secret-value")
            rows = {row.name: row for row in config.describe()}
        self.assertNotIn("sf-secret-value", rows["SOCIONICS_SILICONFLOW_API_KEY"].value)
        self.assertTrue(rows["SOCIONICS_SILICONFLOW_API_KEY"].value)

    def test_slot_constants(self):
        self.assertEqual((slots.DEEPSEEK_SLOT.model, slots.DEEPSEEK_SLOT.mode),
                         ("deepseek-ai/DeepSeek-V4.1-Flash", slots.MODE_FORCED_TOOL))
        self.assertEqual((slots.QWEN_SLOT.model, slots.QWEN_SLOT.mode),
                         ("Qwen/Qwen3.6-35B-A3B", slots.MODE_JSON_SCHEMA))
        self.assertEqual((slots.JUDGE_SLOT.model, slots.JUDGE_SLOT.mode),
                         ("Qwen/Qwen3.5-9B", slots.MODE_JSON_SCHEMA))
        for slot in (slots.DEEPSEEK_SLOT, slots.QWEN_SLOT, slots.JUDGE_SLOT):
            self.assertEqual(slot.base_url(), "https://api.siliconflow.cn/v1")
            self.assertEqual(slot.extra_body, {"enable_thinking": False})
            self.assertEqual(slot.budget_kwargs(100), {"max_tokens": 100})

    def test_panel_takes_first_three_in_preference_order(self):
        with _env_with(OPENAI_API_KEY="k", SOCIONICS_SILICONFLOW_API_KEY="s",
                       SOCIONICS_PANEL_CLAUDE_API_KEY="c", SOCIONICS_PANEL_GEMINI_API_KEY="g"):
            self.assertEqual([s.vendor for s in slots.panel_slots()], ["deepseek", "qwen", "glm"])

    def test_panel_falls_back_to_claude_gemini_without_siliconflow_key(self):
        with _env_with(OPENAI_API_KEY="k", SOCIONICS_PANEL_CLAUDE_API_KEY="c", SOCIONICS_PANEL_GEMINI_API_KEY="g"):
            self.assertEqual([s.vendor for s in slots.panel_slots()], ["gpt", "claude", "gemini"])
        with _env_with(SOCIONICS_SILICONFLOW_API_KEY="s", SOCIONICS_PANEL_GEMINI_API_KEY="g"):
            self.assertEqual([s.vendor for s in slots.panel_slots()], ["deepseek", "qwen", "glm"])
        with _env_with():
            self.assertEqual(slots.panel_slots(), [])

    def test_glm_slot_and_gpt_absent_on_siliconflow(self):
        self.assertEqual((slots.GLM_SLOT.model, slots.GLM_SLOT.mode), ("zai-org/GLM-4.5-Air", slots.MODE_FORCED_TOOL))
        self.assertEqual(slots.GLM_SLOT.extra_body, {"enable_thinking": False})
        self.assertEqual(slots.GLM_SLOT.base_url(), "https://api.siliconflow.cn/v1")
        with _env_with(OPENAI_API_KEY="k", OPENAI_BASE_URL="https://relay.example/v1"):
            self.assertEqual(slots.GPT_SLOT.api_key(), "k")
        with _env_with(OPENAI_API_KEY="k", SOCIONICS_SILICONFLOW_API_KEY="s",
                       OPENAI_BASE_URL="https://api.siliconflow.cn/v1"):
            self.assertIsNone(slots.GPT_SLOT.api_key())
            self.assertEqual([s.vendor for s in slots.panel_slots()], ["deepseek", "qwen", "glm"])

    def test_judge_slot_selection(self):
        with _env_with():
            self.assertIsNone(slots.judge_slot())
        with _env_with(SOCIONICS_PANEL_GEMINI_API_KEY="g"):
            self.assertIs(slots.judge_slot(), slots.GEMINI_SLOT)
        with _env_with(SOCIONICS_PANEL_GEMINI_API_KEY="g", SOCIONICS_SILICONFLOW_API_KEY="s"):
            self.assertIs(slots.judge_slot(), slots.JUDGE_SLOT)


if __name__ == "__main__":
    unittest.main()
