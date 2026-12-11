"""Bounded Azure execution and reusable A4 review verdicts."""

import asyncio
import os
import time
from collections import Counter
from email.utils import parsedate_to_datetime

from .direct import DirectAgent, DirectModelError, ModelInvocationTimeout, StructuredOutputError
from .manual import redact_record
from .store import digest, encode
from .telemetry import record


def review_batches(claims, facts):
    """Keep assertions citing the same source together where batch size permits."""
    frequency = Counter(key for claim in claims for key in set(claim["evidence"]))

    # Prefer a widely shared span as the sort key for assertions with several citations.
    def anchor(claim):
        return min(claim["evidence"], key=lambda key: (-frequency[key], key), default="")

    evidence_sizes = {key: len(encode(facts[key])) for key in frequency if key in facts}
    group, refs, size = [], {}, 0
    for claim in sorted(claims, key=anchor):
        added = {key: facts[key] for key in claim["evidence"] if key in facts and key not in refs}
        claim_size = len(encode(claim))
        cost = claim_size + sum(evidence_sizes[key] for key in added)
        if group and (size + cost > 12000 or len(group) >= 12):
            yield group, list(refs.values())
            group, refs = [], {}
            added = {key: facts[key] for key in claim["evidence"] if key in facts}
            size = 0
            cost = claim_size + sum(evidence_sizes[key] for key in added)
        group.append(claim)
        refs.update(added)
        size += cost
    if group:
        yield group, list(refs.values())


class ReviewRateLimit:
    """Pace HTTP requests, including SDK retries and tool calls, across A4 workers."""

    def __init__(self, totals):
        self.tokens_per_minute = int(os.getenv("FOUNDRY_TPM_PER_LANE", "18000"))
        self.requests_per_minute = int(os.getenv("A4_REVIEW_RPM", "30"))
        if min(self.tokens_per_minute, self.requests_per_minute) < 1:
            raise ValueError("A4 request and token rates must be positive.")
        self.totals = totals
        self.next_request = 0.0
        self.cooldown = 0.0
        self.output_estimate = 512
        self.lock = asyncio.Lock()

    async def request(self, request):
        started = time.monotonic()
        async with self.lock:
            while True:
                delay = max(self.next_request, self.cooldown) - time.monotonic()
                if delay <= 0:
                    break
                await asyncio.sleep(delay)
            # Estimate tokens using the full HTTP payload, including the prompt and tool schemas.
            estimated_tokens = (len(request.content) + 2) // 3 + self.output_estimate
            interval = max(60 / self.requests_per_minute, 60 * estimated_tokens / self.tokens_per_minute)
            self.next_request = time.monotonic() + interval
            self.totals["rate_limit_wait_ms"] += round((time.monotonic() - started) * 1000)
            self.totals["http_requests"] += 1

    async def response(self, response):
        if response.status_code != 429:
            return
        self.totals["throttle_responses"] += 1
        headers = response.headers
        delay = 60 / self.requests_per_minute
        try:
            if milliseconds := headers.get("retry-after-ms"):
                delay = float(milliseconds) / 1000
            elif retry := headers.get("retry-after"):
                try:
                    delay = float(retry)
                except ValueError:
                    delay = parsedate_to_datetime(retry).timestamp() - time.time()
        except (ValueError, TypeError, OverflowError):
            pass
        self.cooldown = max(self.cooldown, time.monotonic() + max(0, delay))

    def observe_output(self, tokens):
        self.output_estimate = max(512, (self.output_estimate + tokens) // 2)


def related(left, right):
    feature = (left.get("feature") or "").strip().casefold()
    return bool(set(left["evidence"]).intersection(right["evidence"]) or
                feature and feature == (right.get("feature") or "").strip().casefold())


def subset(payload, claims):
    ids = {ident for claim in claims for ident in claim["evidence"]}
    origin = {ref["path"] for ref in payload["evidence"] if ref["id"] in ids and "path" in ref}
    hints = [row for row in payload.get("static_hints", []) if row.get("path") in origin or row.get("export_candidate") in origin]
    ids.update(row["support_id"] for row in hints if "support_id" in row)
    return {**payload, "claims": claims, "static_hints": hints,
            "evidence": [ref for ref in payload["evidence"] if ref["id"] in ids],
            "sections": list(dict.fromkeys(claim["section"] for claim in claims))}


def review_signature(settings, assets, schema, sources):
    return digest(encode(["evidence-review-v2", settings, assets, schema.model_json_schema(),
                          [sources.archive_sha256, sources.policy_signature] if sources is not None else None]))


async def run_reviews(contexts, settings, assets, schema, totals, cache, sources):
    workers = int(os.getenv("A4_REVIEW_CONCURRENCY", "2"))
    if workers not in {1, 2}:
        raise ValueError("A4_REVIEW_CONCURRENCY must be 1 or 2.")
    signature = review_signature(settings, assets, schema, sources)
    totals.update(concurrency=workers, fresh_verdicts=0, reused_verdicts=0, batches=0, reused_batches=0,
                  http_requests=0, throttle_responses=0, rate_limit_wait_ms=0, review_signature=signature)
    pacer = ReviewRateLimit(totals)
    work = enumerate(contexts, 1)
    outputs = {}

    def cache_key(kind, payload):
        return f"{cache[1]}/A4/{kind}/{digest(encode([signature, payload]))}.json"

    def read(key):
        try:
            return schema.model_validate_json(cache[0].read(key)).model_dump()
        except KeyError:
            return None

    def write(key, value):
        cache[0].put(key, encode(value))

    async def review(agent, number, payload, *, individual=True):
        claims = payload["claims"]
        original = claims
        batch_key = None
        keys, reused = {}, {}
        totals["batches"] += 1
        if cache:
            batch_key = cache_key("batches", payload)
            if (saved := read(batch_key)) is not None:
                totals["reused_batches"] += 1
                totals["cache_hits"] += 1
                totals["reused_verdicts"] += len(saved["verdicts"])
                return [saved]
            if individual:
                for claim in claims:
                    peers = [peer for peer in claims if related(claim, peer) or peer is claim]
                    context = subset(payload, peers)
                    context["claims"] = [{k: v for k, v in peer.items() if k != "id"} for peer in peers]
                    ident = claim["id"]
                    key = cache_key("verdicts", [context, next(i for i, peer in enumerate(peers) if peer is claim)])
                    keys[ident] = key
                    if (saved := read(key)) is not None:
                        for row in saved["verdicts"] + saved["issues"]:
                            row["claim_id"] = ident
                        reused[ident] = saved
                pending = [claim for claim in claims if claim["id"] not in reused]
                # A request must retain related assertions when reviewing a cache miss.
                if any(related(fresh, cached) for fresh in pending for cached in claims if cached["id"] in reused):
                    reused.clear()
                elif reused:
                    claims = pending
                    if pending:
                        payload = subset(payload, pending)
        if original and not claims:
            totals["cache_hits"] += 1
            totals["reused_verdicts"] += len(reused)
            return list(reused.values())
        record("agent.model_runs", 1, {"agent": "A4"}, kind="counter")
        totals["requests"] += 1
        try:
            result = await agent.invoke(payload, sources=sources)
            value = schema.model_validate(result.data).model_dump()
            ids = {claim["id"] for claim in claims}
            returned = [row["claim_id"] for row in value["verdicts"]]
            if len(returned) != len(ids) or set(returned) != ids:
                raise StructuredOutputError("Each assertion must have exactly one verdict.")
        except (StructuredOutputError, ModelInvocationTimeout) as exc:
            if isinstance(exc, ModelInvocationTimeout):
                totals["timed_out_requests"] = totals.get("timed_out_requests", 0) + 1
            if len(claims) <= 1:
                raise DirectModelError(f"Batch {number}: {exc}") from exc
            midpoint = len(claims) // 2
            totals["split_batches"] = totals.get("split_batches", 0) + 1
            record("agent.split_batches", 1, {"agent": "A4"}, kind="counter")
            left = await review(agent, f"{number}a", subset(payload, claims[:midpoint]), individual=False)
            right = await review(agent, f"{number}b", subset(payload, claims[midpoint:]), individual=False)
            totals["reused_verdicts"] += len(reused)
            combined = [*reused.values(), *left, *right]
            if cache:
                write(batch_key, {name: [item for result in combined for item in result[name]]
                                  for name in ("verdicts", "issues", "gaps")})
            return combined
        except DirectModelError as exc:
            raise DirectModelError(f"Batch {number}: {exc}") from exc
        totals["model"] = result.model
        totals["input_tokens"] += result.input_tokens
        totals["output_tokens"] += result.output_tokens
        pacer.observe_output(result.output_tokens)
        totals["fresh_verdicts"] += len(returned)
        totals["reused_verdicts"] += len(reused)
        value["issues"] = [issue for issue in value["issues"] if issue["claim_id"] in ids]
        value = redact_record(value)
        if cache:
            if not reused:
                write(batch_key, value)
            # Preserve batch-level gaps in the exact batch cache. They cannot be
            # attributed to an individual assertion when the batch changes.
            if not value["gaps"]:
                for verdict in value["verdicts"]:
                    ident = verdict["claim_id"]
                    if ident in keys:
                        issues = [issue for issue in value["issues"] if issue["claim_id"] == ident]
                        write(keys[ident], {"verdicts": [verdict], "issues": issues, "gaps": []})
        return [*reused.values(), value]

    async with DirectAgent("A4", settings, request_hooks={"request": [pacer.request],
                                                        "response": [pacer.response]}) as agent:
        async def worker():
            for number, context in work:
                payload = context.model_dump(mode="json")
                if sources is None:
                    for name in ("static_hints", "related_members"):
                        payload.pop(name)
                for name in ("claims", "static_hints", "gaps", "feedback"):
                    if name in payload:
                        payload[name] = redact_record(payload[name])
                outputs[number] = await review(agent, number, payload)

        tasks = [asyncio.create_task(worker()) for _ in range(workers)]
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    return [result for number in sorted(outputs) for result in outputs[number]]
