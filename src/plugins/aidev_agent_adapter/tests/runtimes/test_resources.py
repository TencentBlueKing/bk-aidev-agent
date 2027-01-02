from aidev_agent_adapter.runtimes import resources
from aiohttp import web


async def test_listener_and_token_reused_until_runtime_exit():
    async with resources.lifetime() as state:
        token = state.trace_token
        ports = []
        for _ in range(2):
            runner = web.AppRunner(web.Application())
            await runner.setup()
            await resources.listen(runner, "trace")
            ports.append(runner.addresses[0][1])
            await runner.cleanup()
            assert resources.current().trace_token == token
        assert ports[0] == ports[1]
    assert resources.current() is None
    assert state.listeners["trace"].fileno() == -1
