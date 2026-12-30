"""AI question cards: one local tool, a durable card, and answers as normal messages."""

import json
import unittest
from tempfile import TemporaryDirectory

from cynthia.tools import ASK, NAMES, WEATHER, Ask, ToolCall, revision
from .tool_lab import TOKEN, ToolLab

CARD = {"question": "周末想去哪？", "options": ["海边", "山里", "在家"]}
OTHER = {"Authorization": "Bearer device2"}


def events(text, prefix="ask"):
    out = []
    for block in text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if lines.get("event", "").startswith(prefix) or prefix == "*":
            out.append((lines.get("event"), json.loads(lines["data"])))
    return out


class Contract(unittest.TestCase):
    def test_schema_and_revision(self):
        Ask.model_validate(CARD)
        for bad in [{"question": "", "options": ["a", "b"]}, {"question": "q", "options": ["a"]},
                    {"question": "q", "options": ["a", "b", "c", "d", "e"]},
                    {"question": "q", "options": ["a", " a "]}, {"question": "q", "options": ["a", "x" * 41]},
                    {"question": "q", "options": ["a", 3]}]:
            with self.assertRaises(ValueError):
                Ask.model_validate(bad)
        self.assertEqual(revision([ASK]), "none-v1+ask-v1")
        self.assertEqual(revision(sorted([ASK, WEATHER])), "read-v1+ask-v1")
        with self.assertRaises(ValueError):
            ToolCall(attempt_id="a", call_id="c", name=ASK, args=CARD, run_id="r", action_key="k",
                     toolset_revision="read-v1", deadline=0)


class CardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.lab = ToolLab(directory.name)
        self.lab.steps = [(ASK, CARD)]

    def session(self, **options):
        return self.lab.run(token=TOKEN, internal=self.lab.service(), ask_user=True, life_binding="phone",
                            **options)

    async def first_card(self, client):
        turn = await self.lab.send("周末有空")
        await self.lab.wait(turn)
        self.lab.steps = []
        return turn, (await client.get("/v1/messages")).json()

    async def test_card_is_created_restored_and_answered(self):
        async with self.session() as client:
            turn, snapshot = await self.first_card(client)
            call = self.lab.calls[0]
            self.assertEqual(call["tool_names"], [ASK])
            self.assertEqual(call["toolset_revision"], "none-v1+ask-v1")
            answer = snapshot["messages"][1]
            self.assertEqual(answer["content"], "模拟中间步骤\n\n周末想去哪？")
            self.assertEqual(answer["ask"], {"ask_id": answer["ask"]["ask_id"], **CARD, "state": "open",
                                             "choice": None})
            card = snapshot["open_ask"]
            self.assertEqual((card["ask_id"], card["message_id"], card["turn_id"], card["state"]),
                             (answer["ask"]["ask_id"], answer["id"], turn, "open"))
            self.assertEqual([t["label"] for t in answer["tools"]], ["提问"])
            replay = (await client.get("/v1/events?follow=false")).text
            kinds = [k for k, _ in events(replay, "*")]
            self.assertLess(kinds.index("message.created", 1), kinds.index("ask"))
            self.assertLess(kinds.index("ask"), kinds.index("turn.completed"))
            self.assertEqual(events(replay)[0][1], card)
            activity = await self.lab.wait(turn)
            self.assertEqual([(t["name"], t["state"]) for t in activity["tools"]], [(ASK, "completed")])
            self.assertEqual(activity["usage"][0]["stop"], "tool_use")
            latest = (await client.get("/v1/usage/latest")).json()["latest"]
            self.assertEqual(latest["message_id"], answer["id"])

            reply = await client.post("/v1/messages", json={"client_message_id": "2", "content": "B. 山里",
                                                            "ask_answer": {"ask_id": card["ask_id"], "choice": 1}})
            self.assertEqual(reply.status_code, 202, reply.text)
            await self.lab.wait(reply.json()["turn_id"])
            prompt = str(self.lab.calls[-1]["messages"][-1])
            self.assertIn("【你刚才问】周末想去哪？", prompt)
            self.assertIn("主人选了 B（山里）", prompt)
            snapshot = (await client.get("/v1/messages")).json()
            self.assertIsNone(snapshot["open_ask"])
            self.assertEqual(snapshot["messages"][1]["ask"]["state"], "answered")
            self.assertEqual(snapshot["messages"][1]["ask"]["choice"], 1)
            updated = events((await client.get("/v1/events?follow=false")).text, "ask.updated")
            self.assertEqual([(d["state"], d["choice"]) for _, d in updated], [("answered", 1)])
            again = await client.post("/v1/messages", json={"client_message_id": "3", "content": "A",
                                                            "ask_answer": {"ask_id": card["ask_id"], "choice": 0}})
            self.assertEqual((again.status_code, again.json()["code"]), (409, "ask_closed"))

    async def test_dismiss_then_next_prompt_mentions_skip(self):
        async with self.session() as client:
            _, snapshot = await self.first_card(client)
            ask_id = snapshot["open_ask"]["ask_id"]
            url = f"/v1/asks/{ask_id}/dismiss"
            self.assertEqual((await client.post(url, headers=OTHER)).status_code, 403)
            self.assertEqual((await client.post(url)).json(), {"ask_id": ask_id, "state": "dismissed"})
            self.assertEqual((await client.post(url)).status_code, 200)
            self.assertEqual((await client.post("/v1/asks/" + "f" * 32 + "/dismiss")).status_code, 404)
            late = await client.post("/v1/messages", json={"client_message_id": "2", "content": "A",
                                                           "ask_answer": {"ask_id": ask_id, "choice": 0}})
            self.assertEqual(late.json()["code"], "ask_closed")
            await self.lab.wait(await self.lab.send("算了，聊点别的", key="3"))
            self.assertIn("主人看到了这个问题，但关掉了卡片", str(self.lab.calls[-1]["messages"][-1]))
            await self.lab.wait(await self.lab.send("再聊", key="4"))
            self.assertNotIn("【你刚才问】", str(self.lab.calls[-1]["messages"][-1]))

    async def test_typing_past_card_voids_it_and_free_text_answer(self):
        async with self.session() as client:
            _, snapshot = await self.first_card(client)
            await self.lab.wait(await self.lab.send("先不说这个", key="2"))
            self.assertNotIn("【你刚才问】", str(self.lab.calls[-1]["messages"][-1]))
            snapshot = (await client.get("/v1/messages")).json()
            self.assertIsNone(snapshot["open_ask"])
            self.assertEqual(snapshot["messages"][1]["ask"]["state"], "void")
            bad = await client.post("/v1/messages", json={"client_message_id": "3", "content": "x",
                                                          "ask_answer": {"ask_id": "a" * 32, "choice": 9}})
            self.assertEqual(bad.status_code, 422)
            # A fresh card answered in free text.
            self.lab.steps = [(ASK, CARD)]
            await self.lab.wait(await self.lab.send("那周末呢", key="4"))
            self.lab.steps = []
            card = (await client.get("/v1/messages")).json()["open_ask"]
            out = await client.post("/v1/messages", json={"client_message_id": "5", "content": "去看展",
                                                          "ask_answer": {"ask_id": card["ask_id"], "choice": None}})
            await self.lab.wait(out.json()["turn_id"])
            self.assertIn("用自己的话回答", str(self.lab.calls[-1]["messages"][-1]))
            out_of_range = await client.post("/v1/messages", json={
                "client_message_id": "6", "content": "x", "ask_answer": {"ask_id": card["ask_id"], "choice": 3}})
            self.assertEqual(out_of_range.status_code, 409)

    async def test_channel_turns_and_disabled_controls_get_no_card(self):
        async with self.session() as client:
            self.lab.steps = []
            await self.lab.wait(await self.lab.send("来自其他渠道", device=2))
            self.assertEqual(self.lab.calls[-1]["tool_names"], [])
            tools = (await client.get("/v1/controls/tools")).json()["tools"]
            self.assertEqual(tools, [{"name": ASK, "enabled": True, "available": True, "risk": "local"}])
            controls = (await client.get("/v1/controls")).json()
            settings = dict(controls["settings"], disabled_tools=[ASK])
            put = await client.put("/v1/controls", json={"revision": controls["revision"], "settings": settings})
            self.assertEqual(put.status_code, 200, put.text)
            await self.lab.wait(await self.lab.send("现在呢", key="2"))
            self.assertEqual(self.lab.calls[-1]["tool_names"], [])
            boot = (await client.get("/v1/bootstrap")).json()
            self.assertTrue(boot["features"]["ask_user"])

    async def test_mixed_toolset_reads_then_asks(self):
        self.lab.steps = [(WEATHER, {"city": "杭州"}), (ASK, CARD)]
        async with self.session(tools=NAMES) as client:
            turn = await self.lab.send("周末天气怎么样，去哪玩")
            await self.lab.wait(turn)
            self.assertEqual(self.lab.calls[0]["tool_names"], sorted([*NAMES, ASK]))
            snapshot = (await client.get("/v1/messages")).json()
            answer = snapshot["messages"][1]
            self.assertEqual(answer["content"], "模拟中间步骤\n\n周末想去哪？")
            self.assertEqual([t["name"] for t in answer["tools"]], [WEATHER, ASK])
            self.assertEqual(snapshot["open_ask"]["question"], "周末想去哪？")

    async def test_regenerate_voids_previous_card(self):
        async with self.session() as client:
            turn, snapshot = await self.first_card(client)
            first = snapshot["open_ask"]["ask_id"]
            response = await client.post(f"/v1/turns/{turn}/regenerate", json={"request_id": "r", "version": 1})
            self.assertEqual(response.status_code, 202)
            async with __import__("asyncio").timeout(4):
                while (await client.get("/v1/messages")).json()["messages"][1]["version"] != 2:
                    await __import__("asyncio").sleep(0.01)
            snapshot = (await client.get("/v1/messages")).json()
            self.assertIsNone(snapshot["open_ask"])
            self.assertNotIn("ask", snapshot["messages"][1])
            updated = events((await client.get("/v1/events?follow=false")).text, "ask.updated")
            self.assertEqual([(d["ask_id"], d["state"]) for _, d in updated], [(first, "void")])


if __name__ == "__main__":
    unittest.main()
