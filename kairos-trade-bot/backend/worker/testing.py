import asyncio


async def run_isolated(jobs):
    """Await independent user jobs without allowing one exception to cancel peers."""
    return await asyncio.gather(*jobs, return_exceptions=True)
