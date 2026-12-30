import asyncio
import unittest
from tempfile import TemporaryDirectory

from cynthia import controls
from cynthia.controls import Ceiling
from cynthia.integration import SummaryPolicy
from cynthia.store import Store
from cynthia.tools import NAMES
from tests.mood_lab import MoodLab, CARE
from tests.tool_lab import TOKEN

OTHER = {"Authorization":"Bearer device2"}
PATH="/v1/controls"


class ControlTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.lab = MoodLab(self.enterContext(TemporaryDirectory()))
        self.costs = (
            Ceiling(purpose="mood", model="demo", unit="CNY", amount=30),
            Ceiling(purpose="mood", model="economy", unit="CNY", amount=10),
            Ceiling(purpose="summary", model="summary-pool", unit="CNY", amount=12),
        )

    def session(self):
        return self.lab.run(internal=self.lab.service(), token=TOKEN, life_binding="phone",
                            mood_models=("demo","economy"), summary=SummaryPolicy("summary-pool"),
                            background_costs=self.costs, delay=600)

    async def test_private_settings_and_memory(self):
        async with self.session() as client:
            for suffix in ("","/cache","/tools","/recall"):
                self.assertEqual((await client.get(PATH+suffix,headers=OTHER)).status_code,403)
            tid = await self.lab.send("花开了")
            await self.lab.wait(tid)
            self.assertIn("喝茶",(await client.get(PATH+"/recall")).json()["text"])
            self.assertEqual(len(self.lab.queries),1)
            self.assertEqual((await client.put("/v1/memory",headers=OTHER,json={"paused":True})).status_code,403)
            path="/v1/turns/"+tid+"/memory/skip"
            self.assertEqual((await client.post(path,headers=OTHER)).status_code,403)
            self.assertTrue((await client.post(path)).json()["withdrawn"])
            await client.put("/v1/memory",json={"paused":True})
            self.assertEqual((await client.get(PATH+"/recall")).json(),{})

    async def test_disable_all_tools_and_cache_projection(self):
        async with self.lab.session(life_binding="phone",delay=None) as client:
            catalog=(await client.get(PATH+"/tools")).json()["tools"]
            self.assertEqual({t["name"] for t in catalog if t["available"]},set(NAMES))
            cfg=dict(revision=0,settings={"disabled_tools":list(NAMES)})
            self.assertEqual((await client.put(PATH,json=cfg,headers=OTHER)).status_code,403)
            self.assertEqual((await client.put(PATH,json=cfg)).status_code,200)
            self.assertEqual((await client.put(PATH,json=cfg)).status_code,409)
            tid=await self.lab.send("测试",device=2)
            await self.lab.wait(tid)
            self.assertFalse(self.lab.calls[-1]["tool_names"])
            self.assertFalse(self.lab.reads)
            history=(await client.get(PATH+"/cache")).json()["items"]
            self.assertEqual(len(history),1)
            self.assertEqual(history[0]["input"],100)
            self.assertNotIn("content",history[0])
            await client.delete("/v1/turns/"+tid+"?version=1")
            self.assertFalse((await client.get(PATH+"/cache")).json()["items"])
        async with self.lab.session(life_binding="phone",delay=None) as client:
            self.assertEqual((await client.get(PATH)).json()["revision"],1)

    async def test_economy_hold_no_double_spend_and_settlement(self):
        self.lab.responses=[CARE]
        self.lab.release.clear()
        self.addCleanup(self.lab.release.set)
        async with self.session() as c:
            limits=dict(day=20,month=20,mood=12,summary=18)
            cfg=dict(revision=0,settings=dict(enabled=True,economy=True,CNY=limits))
            (await c.put(PATH,json=cfg)).raise_for_status()
            (await c.put("/v1/life/settings",json=dict(revision=0,settings=dict(
                mood_enabled=True,mood_model="demo")))).raise_for_status()
            await self.lab.wait(await self.lab.send("今天有点累"))
            await asyncio.wait_for(self.lab.started.wait(),3)
            self.assertEqual(self.lab.calls[-1]["model_ref"],"economy")
            held=(await c.get(PATH)).json()["usage"]["CNY"]
            self.assertEqual(held["held"],10)
            self.assertEqual(held["day"],10)
            from types import SimpleNamespace
            with Store(self.lab.path)._transaction(write=True) as db:
                services=SimpleNamespace(background_costs=self.costs)
                self.assertEqual(controls.authorize(db,services,"summary","summary-pool"),(None,None))
            self.lab.release.set()
            async with asyncio.timeout(4):
                while (await c.get(PATH)).json()["usage"]["CNY"]["held"]:
                    await asyncio.sleep(.02)
            spent=(await c.get(PATH)).json()["usage"]["CNY"]
            self.assertEqual(spent["day"],7)
            self.assertEqual(spent["month"],7)
            with Store(self.lab.path)._transaction(write=True) as db:
                self.assertEqual(controls.authorize(db,services,"summary","summary-pool")[0],"summary-pool")
            await self.lab.wait(await self.lab.send("第二次",key="two"))
            async with asyncio.timeout(3):
                while not (await c.get(PATH)).json()["blocked"]:
                    await asyncio.sleep(.03)
            self.assertEqual([p["purpose"] for p in self.lab.calls],["chat","mood","chat"])

    async def test_unknown_price_or_unit_never_uses_other_currency(self):
        async with self.session() as c:
            (await c.put(PATH,json=dict(revision=0, settings=dict(enabled=True,economy=True,
                credits=dict(day=1000,month=1000,mood=1000))))).raise_for_status()
            from types import SimpleNamespace
            services=SimpleNamespace(background_costs=self.costs)
            with Store(self.lab.path)._transaction(write=True) as db:
                self.assertEqual(controls.authorize(db,services,"mood","demo"),(None,None))
                services.background_costs = (Ceiling(purpose="mood", model="free", unit="CNY", amount=0),)
                self.assertEqual(controls.authorize(db,services,"mood","free"),(None,None))
                self.assertEqual(controls.authorize(db,services,"draft","unpriced"),(None,None))
            self.assertEqual({r["reason"] for r in (await c.get(PATH)).json()["blocked"]},{"limit","unknown_price"})
            self.assertEqual((await c.put(PATH,json=dict(revision=1,settings={"disabled_tools":["invalid"]}))).status_code,422)


    async def test_low_balance_chooses_only_a_healthy_route(self):
        from types import SimpleNamespace
        async with self.session() as c:
            limits=dict(day=100,month=100,mood=100)
            cfg=dict(revision=0,settings=dict(enabled=True,economy=True,balance_guard=True,CNY=limits))
            (await c.put(PATH,json=cfg)).raise_for_status()
            routes=tuple(rate.model_copy(update={"sites":(rate.model,)}) for rate in self.costs)
            services=SimpleNamespace(background_costs=routes, balance_ok=lambda site: site=="economy")
            with Store(self.lab.path)._transaction(write=True) as db:
                self.assertEqual(controls.authorize(db,services,"mood","demo")[0],"economy")
                services.balance_ok=None
                self.assertEqual(controls.authorize(db,services,"mood","demo"),(None,None))
            self.assertEqual((await c.get(PATH)).json()["blocked"][0]["reason"],"balance")
