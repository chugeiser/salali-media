"""Progress sampling and one outstanding edit per job."""

import asyncio
import time
from collections import deque

from .ui import progress_bar


def amount(n):
    if n < 1024:
        return f"{int(n)} Б"
    if n < 2**20:
        return f"{n / 1024:.1f} КиБ"
    return f"{n / 2**20:.2f} МиБ"


def eta(seconds):
    seconds = max(1, round(seconds))
    if seconds < 60:
        return f"{seconds} с"
    return f"{seconds // 60} мин {seconds % 60:02} с"


class Rate:
    def __init__(self, total):
        self.total = total
        self.samples = deque()
        self.last = None

    def update(self, n, now):
        if self.last is not None and now - self.last < 0.5:
            return None
        self.last = now
        self.samples.append((now, n))
        while len(self.samples) > 2 and self.samples[1][0] <= now - 10:
            self.samples.popleft()
        t, b = self.samples[0]
        elapsed = now - t
        result = amount(n)
        if self.total:
            result += f" из {amount(self.total)}"
        if elapsed >= 1 and n > b:
            rate = (n - b) / elapsed
            result += f"\n{amount(rate)}/с"
            if (
                self.total
                and n < self.total
                and elapsed >= 4
                and len(self.samples) >= 3
            ):
                result += f" · осталось ≈{eta((self.total - n) / rate)}"
        if self.total:
            result += "\n" + progress_bar(n * 100 // self.total)
        return result


class Reporter:
    def __init__(self, send):
        self.send = send
        self.task = None
        self.last = None

    async def close(self):
        if self.task is not None:
            task, self.task = self.task, None
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def __call__(self, label, force=False):
        now = time.monotonic()
        if force:
            await self.close()
            await self.send(label)
            self.last = time.monotonic()
        elif self.last is None or now - self.last >= 3:
            if self.task is not None and not self.task.done():
                return
            await self.close()
            self.last = now
            self.task = asyncio.create_task(self.send(label))
