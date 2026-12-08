"""The two sources of documentation the agent can search, behind one interface."""

from typing import Protocol

from copilot.agent.tools import ToolClient
from copilot.retrieval import Retriever, SearchResult


class DocsRetriever(Protocol):
    name: str

    async def search(self, query: str, k: int = 5) -> list[SearchResult]: ...


class LocalDocsRetriever:
    """The week 1 retriever over the local index."""

    name = "local-vector"

    def __init__(self, retriever: Retriever) -> None:
        self._retriever = retriever

    async def search(self, query: str, k: int = 5) -> list[SearchResult]:
        return self._retriever.search(query, k)


class StripeDocsRetriever:
    """Stripe's own documentation search tool, reached through the gateway."""

    name = "stripe-docs-search"

    def __init__(self, tools: ToolClient) -> None:
        self._tools = tools

    async def search(self, query: str, k: int = 5) -> list[SearchResult]:
        result = await self._tools.call("search_stripe_documentation", {"question": query[:1000]})
        if result.is_error:
            return []
        found = []
        for rank, item in enumerate(result.object().get("results") or []):
            url = item.get("url") if isinstance(item, dict) else None
            if not url:
                continue
            found.append(
                SearchResult(
                    chunk_id=-(rank + 1),
                    page_url=url,
                    source_url=url,
                    heading_path=item.get("title") or "",
                    content=item.get("content") or "",
                    score=1.0 / (rank + 1),
                )
            )
        return found[:k]


async def search_all(retriever: DocsRetriever, queries: list[str], k: int) -> list[SearchResult]:
    """Search each query and interleave the results: first of each, then second of each..."""
    lists = [await retriever.search(query, k) for query in queries]
    merged: list[SearchResult] = []
    seen: set[tuple[str, str, str]] = set()
    for rank in range(k):
        for results in lists:
            if rank < len(results):
                result = results[rank]
                key = (result.source_url, result.heading_path, result.content)
                if key not in seen:
                    seen.add(key)
                    merged.append(result)
    return merged[:k]
