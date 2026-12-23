"""Optional literature discovery. Only the requested query goes to Exa."""

from urllib.parse import urlsplit

import httpx

from ..config import DEFAULT_EXA_ENV
from .exa_credentials import resolve_exa_credential


async def exa_search(
    query: str,
    top_k: int = 6,
    *,
    api_key_env: str = DEFAULT_EXA_ENV,
    domains: list[str] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict:
    credential = resolve_exa_credential(api_key_env)
    if not credential.key:
        return {"available": False, "status": credential.status, "results": []}
    if not query.strip() or not 1 <= top_k <= 100:
        raise ValueError("Exa requires a query and 1 to 100 results")
    request = {
        "query": query.strip(),
        "type": "neural",
        "numResults": top_k,
        "contents": {"highlights": True},
    }
    if domains:
        request["includeDomains"] = domains
    try:
        async with httpx.AsyncClient(transport=transport, timeout=20, trust_env=False) as client:
            response = await client.post(
                "https://api.exa.ai/search", headers={"x-api-key": credential.key}, json=request
            )
            if not response.is_success:
                return {
                    "available": False,
                    "status": f"Exa HTTP {response.status_code}",
                    "results": [],
                }
            rows = response.json()["results"]
            if not isinstance(rows, list):
                raise TypeError("invalid results")
            results = []
            for row in rows[:top_k]:
                if not isinstance(row, dict) or not isinstance(row.get("url"), str):
                    continue
                url = urlsplit(row["url"])
                if url.scheme not in ("https", "http") or not url.hostname:
                    continue
                highlights = row.get("highlights")
                results.append(
                    {
                        "title": str(row.get("title") or "").strip(),
                        "url": row["url"],
                        "published_date": row.get("publishedDate"),
                        "highlights": [s.strip() for s in highlights if isinstance(s, str)]
                        if isinstance(highlights, list)
                        else [],
                    }
                )
            return {"available": True, "status": "ok", "results": results}
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        # Error bodies and request objects may contain credentials.
        return {"available": False, "status": f"Exa {type(exc).__name__}", "results": []}
