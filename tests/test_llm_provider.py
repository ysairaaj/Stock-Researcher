"""
Choosing between Ollama and Composer. No model is called.

    ./venv/bin/python -m unittest discover -s tests -v
"""
import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest import mock

import config
from agent.llm_interface import ask_llm


def run_result(status="finished", text='{"final_answer": "ok"}', usage=None):
    return SimpleNamespace(status=status, result=text, error_message="boom", usage=usage)


class ProviderTest(unittest.TestCase):
    def env(self, **values):
        return mock.patch.dict(os.environ, values, clear=True)

    def test_ollama_is_the_default_and_composer_is_not_touched(self):
        reply = mock.Mock()
        reply.json.return_value = {"response": "local"}
        with self.env(), redirect_stdout(io.StringIO()), \
             mock.patch("agent.model_manager.is_server_running", return_value=True), \
             mock.patch("agent.model_manager.requests.post", return_value=reply) as post, \
             mock.patch("cursor_sdk.Agent.prompt") as composer:
            self.assertEqual(ask_llm("hi", "some-model", num_predict=7), "local")
        self.assertEqual(post.call_args.kwargs["json"]["model"], "some-model")
        self.assertEqual(post.call_args.kwargs["json"]["options"]["num_predict"], 7)
        composer.assert_not_called()

    def test_composer_runs_standard_speed_with_no_tools(self):
        with self.env(LLM_PROVIDER="composer", CURSOR_API_KEY="key"), \
             mock.patch("cursor_sdk.Agent.prompt", return_value=run_result()) as prompt:
            self.assertEqual(ask_llm("the question"), '{"final_answer": "ok"}')
        text, options = prompt.call_args.args
        self.assertTrue(text.endswith("\n\nthe question"))
        self.assertEqual(options.model.id, "composer-2.5")
        self.assertEqual([(p.id, p.value) for p in options.model.params], [("fast", "false")])
        self.assertEqual(options.tools, [])
        self.assertEqual(os.listdir(options.local.cwd), [])

    def test_composer_usage_is_recorded_for_spend(self):
        used = SimpleNamespace(input_tokens=10, output_tokens=2, cache_read_tokens=0, cache_write_tokens=0)
        with self.env(LLM_PROVIDER="composer", CURSOR_API_KEY="key"), \
             mock.patch("cursor_sdk.Agent.prompt", return_value=run_result(usage=used)), \
             mock.patch("tools.spend.record_model_usage") as recorded:
            ask_llm("the question")
        recorded.assert_called_once_with(used)

    def test_composer_failures_raise_and_never_fall_back(self):
        with mock.patch("agent.llm_interface.ask_with_fallback") as ollama:
            with self.env(LLM_PROVIDER="composer", CURSOR_API_KEY="key"), \
                 mock.patch("cursor_sdk.Agent.prompt", return_value=run_result("error")):
                with self.assertRaisesRegex(RuntimeError, "boom"):
                    ask_llm("hi")
            with self.env(LLM_PROVIDER="composer"):
                with self.assertRaisesRegex(RuntimeError, "CURSOR_API_KEY"):
                    ask_llm("hi")
        ollama.assert_not_called()

    def test_unknown_provider_is_refused(self):
        with self.env(LLM_PROVIDER="composr"):
            with self.assertRaises(ValueError):
                ask_llm("hi")

    def test_env_file_fills_gaps_without_overriding(self):
        with tempfile.NamedTemporaryFile("w", suffix=".env") as f:
            f.write('# comment\nLLM_PROVIDER=composer\nCURSOR_API_KEY="from-file"\nEMPTY=\n')
            f.flush()
            with self.env(LLM_PROVIDER="ollama"):
                config.load_env(f.name)
                self.assertEqual(os.environ["LLM_PROVIDER"], "ollama")
                self.assertEqual(os.environ["CURSOR_API_KEY"], "from-file")
                self.assertNotIn("EMPTY", os.environ)


if __name__ == "__main__":
    unittest.main()
