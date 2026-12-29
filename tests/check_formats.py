"""Opt-in check against a trusted local Gateway checkout. No service imports."""

import sys
import unittest
from pathlib import Path
from runpy import run_path
from tempfile import TemporaryDirectory

from cynthia.integration import SummaryPolicy
from .lab import Lab


class FormatCheck(unittest.IsolatedAsyncioTestCase):
    async def test_chat_and_summary_isolation(self):
        convert = run_path(str(root / "gateway/converter.py"))
        cache = run_path(str(root / "gateway/pipeline/cache.py"))
        with TemporaryDirectory() as directory:
            lab = Lab(Path(directory) / "summary.db")
            async with lab.run(delay=None, summary=SummaryPolicy("cheap")):
                for i in range(15):
                    await lab.wait(await lab.send(f"测试问题{i:02}", key=str(i)))
        self.assertEqual(len(lab.calls), 16)
        last_summary, first, second = lab.calls[-3:]
        self.assertEqual(last_summary["purpose"], "summary")
        self.assertEqual(first["messages"][:-1], second["messages"][:-3])
        for call in [last_summary, first, second]:
            body = {"model": call["model_ref"], "messages": call["messages"],
                    "system": call["system"], "max_tokens": call["max_output_tokens"],
                    "stream": True}
            ttl = cache["_cache_control_for_ttl"]("5m")
            body = cache["_add_bp1_system"](body, ttl)
            body["messages"] = cache["_add_bp4_last_assistant"](body["messages"], body, ttl)
            chat = convert["anthropic_to_openai"](body)
            self.assertNotIn("cache_control", str(chat))
            for request in (body, chat):
                is_chat = call["purpose"] == "chat"
                for marker in ("测试人设", "测试记忆", "【对话摘要】"):
                    self.assertEqual(str(request).count(marker), int(is_chat))
                self.assertEqual(str(request).count("测试问题00"), 1)
                self.assertEqual(request["model"], "demo" if is_chat else "cheap")
                self.assertNotIn("attempt_id", request)
                self.assertNotIn("run_id", request)

    async def test_text_only_payloads(self):
        convert = run_path(str(root / "gateway/converter.py"))
        cache = run_path(str(root / "gateway/pipeline/cache.py"))
        with TemporaryDirectory() as directory:
            lab = Lab(Path(directory) / "check.db")
            async with lab.run(delay=None):
                for i, text in enumerate(("下午去面试", "结束啦", "结果下周才知道")):
                    await lab.wait(await lab.send(text, key=str(i)))
        for i, call in enumerate(lab.calls):
            # Project only provider fields. Never forward Core's internal metadata.
            body = {
                "model": call["model_ref"], "max_tokens": call["max_output_tokens"],
                "stream": call["stream"], "system": call["system"], "messages": call["messages"],
            }
            ttl = cache["_cache_control_for_ttl"]("5m")
            body = cache["_add_bp1_system"](body, ttl)
            body["messages"] = cache["_add_bp4_last_assistant"](body["messages"], body, ttl)
            self.assertEqual(cache["_count_cache_control"](body), 2 if i else 1)
            self.assertNotIn("cache_control", str(body["messages"][-1]))
            chat = convert["anthropic_to_openai"](body)
            self.assertNotIn("cache_control", str(chat))
            self.assertEqual(chat["messages"][0]["role"], "system")
            self.assertEqual(len(chat["messages"]), i * 2 + 2)
            for request in (body, chat):
                self.assertEqual(str(request).count("测试人设"), 1)
                self.assertEqual(str(request).count("测试记忆"), 1)
                self.assertIn("测试记忆", str(request["messages"][-1]))
                self.assertIn(lab.queries[i], str(request["messages"][-1]))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("python -B -m tests.check_formats PATH_TO_TRUSTED_GATEWAY")
    root = Path(sys.argv.pop()).resolve(strict=True)
    unittest.main(verbosity=2)
