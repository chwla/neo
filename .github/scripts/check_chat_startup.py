"""Local preparation must preserve prompts, selected models and foreground work."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from check_chat_latency import service

from app.services.chat import (
    _PROMPT_AUTHORITY,
    _PROMPT_HIGH,
    _PROMPT_IDENTITY,
    _PROMPT_LOW,
    _PROMPT_WORKSPACE,
    _TURN_CONTEXT_HEADER,
    chat_prompt_prefix,
)
from app.services.current_time import today_for_prompt, weekday_for_prompt
from app.services.provider_runtime.service import ProviderRuntimeService


class StartupChecks(unittest.TestCase):
    def setUp(self):
        self.route = {
            "provider_record": {"provider_type": "ollama", "base_url": "http://localhost:11434"},
            "model_record": {"model_name": "arbitrary-model", "context_window": 32768},
            "model": "arbitrary-model",
        }
        self.settings = SimpleNamespace(
            chat_model_warmup=True,
            chat_num_predict=2048,
            chat_thinking_headroom_tokens=1024,
            ollama_keep_alive="30m",
        )
        self.client = Mock()
        patches = [
            patch("app.services.provider_runtime.service.select", return_value=self.route),
            patch("app.services.provider_runtime.service.get_settings", return_value=self.settings),
            patch(
                "app.services.provider_runtime.service.ollama_loaded_model_names",
                return_value=["another-idle-model"],
            ),
            patch(
                "app.services.provider_runtime.service._reuse_loaded_context",
                side_effect=lambda provider, model, needed: needed,
            ),
            patch("app.services.provider_runtime.service.build_client", return_value=self.client),
            patch("app.services.provider_runtime.streaming.all_live", return_value=set()),
        ]
        self.mocks = [item.start() for item in patches]
        for item in patches:
            self.addCleanup(item.stop)

    def test_prefix_starts_every_system_prompt_in_both_modes(self):
        # The system prompt is identical across turns so a local runtime can reuse it;
        # workspace context moved to a per-turn user message after the history.
        for high in (False, True):
            for workspace in (False, True):
                expected = (
                    _PROMPT_IDENTITY
                    + (_PROMPT_HIGH if high else _PROMPT_LOW)
                    + f"Today's date is {today_for_prompt('Asia/Calcutta')}, a "
                    f"{weekday_for_prompt('Asia/Calcutta')}. Treat it as the present, even when it "
                    "is later than your training data: this year and earlier years are not in the "
                    "future. "
                    + _PROMPT_AUTHORITY
                )
                prefix = chat_prompt_prefix(reasoning=high, timezone="Asia/Calcutta")
                self.assertTrue(prefix.startswith(expected))
                chat = service(high=high)
                messages = chat.build_messages(
                    "private user question",
                    [],
                    chat.build_context("private user question"),
                    project_context="Project: a chess engine" if workspace else None,
                )
                self.assertTrue(messages[0].content.startswith(prefix))
                self.assertNotIn("private user question", prefix)
                self.assertNotIn(_PROMPT_WORKSPACE, messages[0].content)
                turn = [m.content for m in messages[1:-1] if _TURN_CONTEXT_HEADER in m.content]
                self.assertEqual(bool(turn), workspace)
                if workspace:
                    self.assertIn(_PROMPT_WORKSPACE.strip(), turn[0])

    def test_prepares_selected_model_even_when_other_idle_model_is_loaded(self):
        result = ProviderRuntimeService(initialize=False).warm(prefix="public prefix")
        self.assertEqual(result["status"], "warmed")
        self.assertTrue(result["prefix_prepared"])
        self.assertEqual(result["num_ctx"], 4096)
        build = self.mocks[4]
        self.assertEqual(build.call_args.kwargs["num_predict"], 1)
        self.assertTrue(build.call_args.kwargs["disable_thinking"])
        args, kwargs = self.client.chat_with_metadata.call_args
        self.assertEqual([(m.role, m.content) for m in args[0]], [("system", "public prefix")])
        self.assertEqual(kwargs["num_predict"], 1)

    def test_detailed_context_uses_answer_budget_not_one_token_budget(self):
        result = ProviderRuntimeService(initialize=False).warm(prefix="prefix", reasoning=True)
        self.assertEqual(result["num_ctx"], 8192)

    def test_loaded_model_still_needs_prompt_preparation(self):
        self.mocks[2].return_value = ["arbitrary-model"]
        self.assertEqual(
            ProviderRuntimeService(initialize=False).warm(prefix="prefix")["status"], "warmed"
        )

    def test_cloud_and_disabled_warmup_never_generate(self):
        self.route["provider_record"]["provider_type"] = "openai_compatible"
        self.assertEqual(
            ProviderRuntimeService(initialize=False).warm(prefix="prefix")["status"], "not_local"
        )
        self.settings.chat_model_warmup = False
        self.assertEqual(
            ProviderRuntimeService(initialize=False).warm(prefix="prefix")["status"], "disabled"
        )
        self.client.chat_with_metadata.assert_not_called()

    def test_active_answer_takes_priority(self):
        self.mocks[5].return_value = {"active-request"}
        self.assertEqual(
            ProviderRuntimeService(initialize=False).warm(prefix="prefix")["status"], "busy"
        )
        self.client.chat_with_metadata.assert_not_called()

    def test_warmup_failure_is_best_effort(self):
        self.client.chat_with_metadata.side_effect = TimeoutError()
        self.assertEqual(
            ProviderRuntimeService(initialize=False).warm(prefix="prefix")["status"], "failed"
        )

    def test_endpoint_hands_preparation_to_the_shared_worker(self):
        # Deduplication, preemption and "already primed this load" now live in
        # provider_runtime.warmup; the endpoint only decides
        # whether to prepare and returns at once.
        from app.api.routes import chat as api

        self.route.update(provider="ollama", provider_id="local", model_id="one")
        with (
            patch.object(api, "get_settings", return_value=self.settings),
            patch("app.services.provider_runtime.router.select", return_value=self.route),
            patch.object(api, "_prepare_chat", return_value="queued") as prepare,
        ):
            self.assertEqual(api.warm_chat_model()["status"], "started")
            self.assertEqual(
                api.warm_chat_model(api.ChatWarmRequest(effort="high", chat_id=7))["status"],
                "started",
            )
            self.assertEqual(prepare.call_args.args, (7,))
            self.assertEqual(prepare.call_args.kwargs["effort"], "high")
            self.route["provider"] = "openai"
            self.assertEqual(api.warm_chat_model()["status"], "not_local")
            self.settings.chat_model_warmup = False
            self.assertEqual(api.warm_chat_model()["status"], "disabled")
        self.client.chat_with_metadata.assert_not_called()  # nothing generates in the request


if __name__ == "__main__":
    unittest.main()
