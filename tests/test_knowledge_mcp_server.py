import asyncio
import json
import sys
import unittest

try:
    from mcp import Client, StdioServerParameters
except ImportError:  # optional dependency group
    Client = None

EXPECTED = {"search_theory", "get_element", "get_model_a_position", "get_type_profile", "probe_intents"}


async def _run():
    params = StdioServerParameters(command=sys.executable, args=["-m", "socionics_agent.knowledge.mcp_server"])
    async with Client(params) as client:
        listed = await client.list_tools()
        calls = {
            "search_theory": {"query": "Ni 在创造位", "k": 3},
            "get_element": {"element": "Ni"},
            "get_model_a_position": {"position": "creative"},
            "get_type_profile": {"type": "EIE"},
            "probe_intents": {"element": "Ne", "limit": 2},
        }
        results = {name: await client.call_tool(name, args) for name, args in calls.items()}
        bad = await client.call_tool("get_element", {"element": "Xx"})
        return listed.tools, results, bad


@unittest.skipUnless(Client is not None, "mcp not installed")
class McpServerTest(unittest.TestCase):
    def test_list_and_call(self):
        tools, results, bad = asyncio.run(_run())
        self.assertEqual({t.name for t in tools}, EXPECTED)
        for tool in tools:
            self.assertTrue(tool.input_schema["properties"])
        for name, result in results.items():
            self.assertFalse(result.is_error, name)
            self.assertIn("id", json.dumps(result.structured_content or result.content[0].text))
        self.assertTrue(bad.is_error)


if __name__ == "__main__":
    unittest.main()
