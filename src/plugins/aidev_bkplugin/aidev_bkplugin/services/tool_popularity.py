"""每个 Agent 一个短期快照。允许并发覆盖和缓存淘汰，不要求后端支持原子递增。"""

from hashlib import sha256
from heapq import nlargest

from .agent_config import _get_django_cache_backend


class DjangoToolPopularityStore:
    TTL = 7 * 24 * 3600
    DECAY = 0.98
    MAX_TOOLS = 512

    @staticmethod
    def _key(agent_code: str) -> str:
        return "tool_popularity:v1:" + sha256(agent_code.encode()).hexdigest()

    def get_scores(self, agent_code: str) -> dict[str, float]:
        return _get_django_cache_backend().get(self._key(agent_code)) or {}

    def record_usage(self, agent_code: str, names: set[str]) -> None:
        # 在生产者结束的同步上下文重新取 backend 和最新快照，不跨线程持有连接。
        cache = _get_django_cache_backend()
        current = cache.get(self._key(agent_code)) or {}
        scores = {k: v * self.DECAY for k, v in current.items() if v > 0.1}
        for name in names:
            scores[name] = scores.get(name, 0.0) + 1
        if len(scores) > self.MAX_TOOLS:
            scores = dict(nlargest(self.MAX_TOOLS, scores.items(), key=lambda item: item[1]))
        cache.set(self._key(agent_code), scores, timeout=self.TTL)
