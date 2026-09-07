from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from job_source_agent import arrival, llm
from job_source_agent.arrival import CONFIDENT_SCORE, ArrivalScore
from job_source_agent.browser import BrowserSession
from job_source_agent.config import MAX_HOPS, WALK_TIMEOUT
from job_source_agent.models import Hop

ARRIVED = "arrived"
LIKELY = "likely, not certain"
NO_LISTINGS = "no listings found"
UNREACHABLE = "nothing loaded"
TIMED_OUT = "timed out"


@dataclass
class Walk:
    """Everything one walk from a website produced.

    `listings_url` is the best page found rather than the last page visited, and
    `outcome` says why the walk ended so a failure can be told apart from a
    confident success.
    """

    start_url: str
    listings_url: str | None = None
    score: int = 0
    outcome: str = UNREACHABLE
    hops: list[Hop] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """Report whether the walk found something that actually looks like a
        listings page. Returns False when no page loaded, and also when pages
        loaded but none of them showed enough job evidence to count, since
        best-so-far always has *a* page to hand back."""
        return self.listings_url is not None and self.score >= arrival.ARRIVED_SCORE


def _key(url: str) -> str:
    """Reduce a URL to the form used for remembering where we have been, which
    is the host and path without a trailing slash. Delegates to `llm.py` so the
    loop and the ranker never disagree about what counts as the same page."""
    return llm.normalise_for_compare(url)


def _looks_empty(score: ArrivalScore) -> bool:
    """Report whether a page showed no evidence of job rows whatsoever. Returns
    True only when every Tier 1 signal paid nothing, which is the shape of a
    page whose listings failed to load rather than a page that has none."""
    return all(
        score.points.get(signal.name, 0) == 0
        for signal in arrival.SIGNALS
        if signal.tier == 1
    )


async def _render_and_score(
    session: BrowserSession, url: str, allow_retry: bool
) -> tuple[object | None, ArrivalScore | None]:
    """Load one page and score it, rendering a second time if the first result
    shows no job rows at all. Returns the snapshot and its score, or a pair of
    Nones when the page could not be loaded; `allow_retry` is spent once per
    walk so a site that genuinely has no jobs is not loaded twice every hop."""
    snapshot = await session.snapshot(url)
    if snapshot is None:
        return None, None

    score = arrival.score(snapshot)
    if allow_retry and _looks_empty(score):
        again = await session.snapshot(url)
        if again is not None:
            second = arrival.score(again)
            if second.total > score.total:
                return again, second
    return snapshot, score


async def walk(
    start_url: str,
    session: BrowserSession | None = None,
    max_hops: int = MAX_HOPS,
    timeout: float = WALK_TIMEOUT,
) -> Walk:
    """Follow links from a company website until the job listings are found or
    the budget runs out, returning the best page seen along the way.

    Gives up after `timeout` seconds and returns whatever it had found by then,
    because a walk that never finishes is worse than one that finishes badly.
    `asyncio.wait_for` cancels the inner work when the clock runs out, and the
    partial result is still worth returning.
    """
    partial = Walk(start_url=start_url)
    try:
        return await asyncio.wait_for(
            _walk(start_url, session, max_hops, partial), timeout
        )
    except asyncio.TimeoutError:
        partial.outcome = _describe(partial) if partial.listings_url else TIMED_OUT
        return partial


async def _walk(
    start_url: str,
    session: BrowserSession | None,
    max_hops: int,
    result: Walk,
) -> Walk:
    """Do the actual walking, filling in the `Walk` it was handed. Takes the
    result object from the caller rather than creating one so that a walk
    abandoned on timeout still hands back the hops it managed."""
    own_session = session is None
    session = session or BrowserSession()

    visited: set[str] = set()
    leftovers: list[llm.Candidate] = []
    retry_available = True
    url: str | None = start_url

    try:
        for _ in range(max_hops):
            if url is None:
                break
            visited.add(_key(url))

            snapshot, score = await _render_and_score(session, url, retry_available)

            if snapshot is None:
                result.hops.append(Hop(url=url, reason="page would not load", score=0))
                url = leftovers.pop(0).href if leftovers else None
                continue

            if _looks_empty(score):
                retry_available = False
            visited.add(_key(snapshot.url))

            if score.total > result.score or result.listings_url is None:
                result.listings_url = snapshot.url
                result.score = score.total

            if score.total >= CONFIDENT_SCORE:
                result.hops.append(
                    Hop(url=snapshot.url, reason=score.reason, score=score.total)
                )
                break

            picked = await llm.choose(snapshot, visited, arrival_note=score.reason)
            if picked is None:
                result.hops.append(
                    Hop(url=snapshot.url, reason="nothing worth following", score=score.total)
                )
                url = leftovers.pop(0).href if leftovers else None
                continue

            result.hops.append(
                Hop(url=snapshot.url, reason=", ".join(picked.why), score=score.total)
            )
            leftovers = [
                candidate
                for candidate in llm.shortlist(snapshot, visited)
                if _key(candidate.href) != _key(picked.href)
            ]
            url = picked.href
    finally:
        if own_session:
            await session.close()

    result.outcome = _describe(result)
    return result


def _describe(result: Walk) -> str:
    """Say how the walk ended, judged on the best page found rather than on how
    the loop happened to exit. Returns one of the four outcome strings, because
    running out of links after finding the listings page is a success and
    running out after finding nothing is not."""
    if result.listings_url is None:
        return UNREACHABLE
    if result.score >= CONFIDENT_SCORE:
        return ARRIVED
    if result.score >= arrival.ARRIVED_SCORE:
        return LIKELY
    return NO_LISTINGS


def format_walk(result: Walk, quiet: bool = False) -> str:
    """Lay out one walk as text, hop by hop, ending with the page it settled on.
    Returns the whole report as a single string so callers can print it or log
    it."""
    lines = [f"start  : {result.start_url}"]
    if not quiet:
        lines.append("")
        for number, hop in enumerate(result.hops, 1):
            lines.append(f"  hop {number}  [{hop.score:>2}]  {hop.url}")
            lines.append(f"           {hop.reason}")
        lines.append("")
    lines.append(f"answer : {result.listings_url or 'none found'}")
    lines.append(f"score  : {result.score}/{arrival.MAX_SCORE}")
    lines.append(f"outcome: {result.outcome}  ({len(result.hops)} hops)")
    return "\n".join(lines)


def main() -> int:
    """Walk one website from the command line and print the trace. Returns 1
    when nothing was found, so a failure is visible without reading the
    output."""
    import argparse

    parser = argparse.ArgumentParser(description="Walk a website to its job listings.")
    parser.add_argument("url")
    parser.add_argument("--max-hops", type=int, default=MAX_HOPS)
    parser.add_argument("--quiet", action="store_true", help="final answer only")
    args = parser.parse_args()

    result = asyncio.run(walk(args.url, max_hops=args.max_hops))
    print(format_walk(result, args.quiet))
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
