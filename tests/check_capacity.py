"""Local Linux smoke benchmark for synthetic chat history. No services or credentials."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import resource
from tempfile import TemporaryDirectory
from time import perf_counter

from cynthia.store import Store


def check():
    # Limits apply to this benchmark process only.
    cpus = sorted(os.sched_getaffinity(0))[:2]
    os.sched_setaffinity(0, cpus)
    soft, hard = resource.getrlimit(resource.RLIMIT_AS)
    limit = 512 * 1024**2
    resource.setrlimit(resource.RLIMIT_AS, (min(limit,soft) if soft>=0 else limit, hard))
    with TemporaryDirectory() as tmp:
        store = Store(Path(tmp) / "synthetic.db")
        store.initialize()
        with store._transaction(write=True) as db:
            for i in range(10000):
                turn = str(i)
                db.execute("INSERT INTO turns(id,state) VALUES (?,'completed')",(turn,))
                store._message(db,turn,"user",f"今天看到了第{i}颗星星。",None,"fixture",turn)
                store._message(db,turn,"assistant","一起去看看月亮吧。"*20,None,"fixture")

        def pages():
            cursor = 20001
            times = []
            for _ in range(100):
                start = perf_counter()
                items = store.snapshot(cursor)["messages"]
                times.append(1000*(perf_counter()-start))
                assert [m["seq"] for m in items] == list(range(cursor-40,cursor))
                cursor = items[0]["seq"]
            return times

        with ThreadPoolExecutor(max_workers=2) as pool:
            a,b = pool.submit(pages),pool.submit(pages)
            times = sorted(a.result()+b.result())
        start = perf_counter()
        hit = store.search("第0颗",20001,40)["messages"]
        assert len(hit)==1 and hit[0]["seq"]==1
        search = 1000*(perf_counter()-start)
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024
        print(f"{len(cpus)} CPUs, 20000 messages, 2 readers × 100 pages × 40 messages")
        print(f"p50={times[99]:.1f}ms p95={times[189]:.1f}ms full scan={search:.1f}ms peak RSS={peak:.1f}MiB")


if __name__ == "__main__":
    check()
