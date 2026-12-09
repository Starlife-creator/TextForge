"""R3 P3-18 回归：每 run 的 SSE 订阅数须有上限。

此前订阅无上限，多窗口/异常客户端可无限累积队列。
第 9 个订阅必须被拒（error 事件）且不注册。
"""
import asyncio

from routes import events as events_mod
from routes import state


def test_ninth_subscriber_rejected():
    rid = "run-cap-test"
    state.current_run_id = rid
    events_mod._subscribers[rid] = [
        asyncio.Queue() for _ in range(events_mod.MAX_SUBSCRIBERS_PER_RUN)
    ]

    async def main():
        gen = events_mod._event_stream(rid)
        try:
            first = await gen.__anext__()
            return first
        finally:
            await gen.aclose()

    try:
        first = asyncio.run(main())
        assert "too_many_subscribers" in first
        assert len(events_mod._subscribers[rid]) == \
            events_mod.MAX_SUBSCRIBERS_PER_RUN
    finally:
        events_mod._subscribers.pop(rid, None)
        state.current_run_id = None
