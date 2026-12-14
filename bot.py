import math
import os
import re
import time
import uuid
from datetime import datetime, timezone
from threading import RLock
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse


app = FastAPI(title="Vera Merchant Assistant")
store: dict[str, dict[str, tuple[int, dict[str, Any]]]] = {
    scope: {} for scope in ("category", "merchant", "customer", "trigger")
}
conversations: dict[str, dict[str, Any]] = {}
sent: set[tuple[str, str]] = set()
opted_out: set[str] = set()
lock = RLock()
started = time.monotonic()


def stamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def get_context(scope: str, context_id: str) -> dict[str, Any]:
    if not isinstance(context_id, str):
        return {}
    entry = store[scope].get(context_id)
    return entry[1] if entry else {}


async def read_json(request: Request) -> dict[str, Any] | None:
    try:
        body = await request.json()
    except (ValueError, TypeError):
        return None
    return body if isinstance(body, dict) else None


def invalid_request(reason: str) -> JSONResponse:
    return JSONResponse({"reason": reason}, status_code=400)


@app.get("/v1/healthz")
def health() -> dict[str, Any]:
    with lock:
        return {
            "status": "ok",
            "uptime_seconds": int(time.monotonic() - started),
            "contexts_loaded": {scope: len(contexts) for scope, contexts in store.items()},
        }


@app.get("/v1/metadata")
def metadata() -> dict[str, Any]:
    members = [member.strip() for member in os.getenv("TEAM_MEMBERS", "").split(",") if member.strip()]
    return {
        "team_name": os.getenv("TEAM_NAME", "Vera Bot"),
        "team_members": members,
        "model": "deterministic-rules",
        "approach": "Versioned context retrieval and grounded research digest conversation",
        "contact_email": os.getenv("CONTACT_EMAIL", ""),
        "version": "1.0.0",
        "submitted_at": os.getenv("SUBMITTED_AT", ""),
    }


@app.post("/v1/context")
async def context(request: Request) -> Any:
    body = await read_json(request)
    if body is None:
        return JSONResponse({"accepted": False, "reason": "invalid_context"}, status_code=400)

    scope = body.get("scope")
    context_id = body.get("context_id")
    version = body.get("version")
    payload = body.get("payload")
    if (
        not isinstance(scope, str)
        or scope not in store
        or not isinstance(context_id, str)
        or not context_id.strip()
        or type(version) is not int
        or version < 1
        or not isinstance(payload, dict)
    ):
        return JSONResponse({"accepted": False, "reason": "invalid_context"}, status_code=400)

    with lock:
        previous = store[scope].get(context_id)
        if previous and version <= previous[0]:
            return JSONResponse(
                {
                    "accepted": False,
                    "reason": "stale_version",
                    "current_version": previous[0],
                },
                status_code=409,
            )
        store[scope][context_id] = (version, payload)

    return {
        "accepted": True,
        "ack_id": f"ack_{context_id}_v{version}",
        "stored_at": stamp(),
    }


def compose(
    category: dict[str, Any],
    merchant: dict[str, Any],
    trigger: dict[str, Any],
    trigger_id: str,
) -> dict[str, Any] | None:
    if trigger.get("scope") != "merchant" or trigger.get("kind") != "research_digest":
        return None

    payload = trigger.get("payload")
    if not isinstance(payload, dict):
        return None
    category_slug = merchant.get("category_slug")
    if (
        not isinstance(category_slug, str)
        or payload.get("category", category_slug) != category_slug
        or category.get("slug") != category_slug
    ):
        return None

    digest = category.get("digest")
    if not isinstance(digest, list):
        return None
    item = next(
        (
            candidate
            for candidate in digest
            if isinstance(candidate, dict) and candidate.get("id") == payload.get("top_item_id")
        ),
        None,
    )
    if not item:
        return None
    title = item.get("title")
    source = item.get("source")
    if not isinstance(title, str) or not title.strip() or not isinstance(source, str) or not source.strip():
        return None

    identity = merchant.get("identity")
    if not isinstance(identity, dict):
        identity = {}
    first_name = identity.get("owner_first_name")
    name = first_name or identity.get("name") or "Hello"
    if not isinstance(name, str) or not name.strip():
        name = "Hello"
    if category_slug == "dentists" and isinstance(first_name, str) and first_name:
        name = f"Dr. {first_name}"

    summary = item.get("summary")
    fact = summary.strip() if isinstance(summary, str) and summary.strip() else title.strip()
    anchor = ""
    aggregate = merchant.get("customer_aggregate")
    if not isinstance(aggregate, dict):
        aggregate = {}
    count = aggregate.get("high_risk_adult_count")
    if (
        item.get("patient_segment") == "high_risk_adults"
        and isinstance(count, int)
        and not isinstance(count, bool)
        and count > 0
    ):
        anchor = f" Your records flag {count} high-risk adults."

    hook = f"{title.strip()}. {fact}{anchor} Source: {source.strip()}."
    question = "Want the practical takeaway for your business?"
    body = f"{name}, {hook} {question}"

    voice = category.get("voice")
    taboo_words = voice.get("vocab_taboo", []) if isinstance(voice, dict) else []
    if isinstance(taboo_words, list) and any(
        isinstance(word, str) and word and word.casefold() in body.casefold()
        for word in taboo_words
    ):
        return None

    suppression_key = trigger.get("suppression_key")
    if not isinstance(suppression_key, str) or not suppression_key.strip():
        suppression_key = trigger.get("id")
    if not isinstance(suppression_key, str) or not suppression_key.strip():
        suppression_key = trigger_id

    return {
        "body": body,
        "cta": "open_ended",
        "send_as": "vera",
        "suppression_key": suppression_key,
        "rationale": "Matched the trigger digest ID to the merchant category and used only supplied facts.",
        "template_name": "vera_research_digest_v1",
        "template_params": [name, hook, question],
    }


def urgency(trigger: dict[str, Any]) -> float:
    value = trigger.get("urgency", 0)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return 0
    return float(value)


@app.post("/v1/tick")
async def tick(request: Request) -> Any:
    body = await read_json(request)
    if body is None:
        return invalid_request("invalid_request")
    now_value = body.get("now")
    if not isinstance(now_value, str):
        return invalid_request("invalid_now")
    try:
        now = parse_timestamp(now_value)
    except ValueError:
        return invalid_request("invalid_now")

    trigger_ids = body.get("available_triggers")
    if not isinstance(trigger_ids, list) or any(
        not isinstance(trigger_id, str) or not trigger_id for trigger_id in trigger_ids
    ):
        return invalid_request("invalid_available_triggers")

    actions = []
    with lock:
        ordered_ids = sorted(
            set(trigger_ids),
            key=lambda trigger_id: (-urgency(get_context("trigger", trigger_id)), trigger_id),
        )
        for trigger_id in ordered_ids:
            trigger = get_context("trigger", trigger_id)
            merchant_id = trigger.get("merchant_id")
            if not isinstance(merchant_id, str) or not merchant_id or merchant_id in opted_out:
                continue
            merchant = get_context("merchant", merchant_id)

            expires_at = trigger.get("expires_at")
            if expires_at:
                if not isinstance(expires_at, str):
                    continue
                try:
                    if parse_timestamp(expires_at) <= now:
                        continue
                except ValueError:
                    continue

            category = get_context("category", merchant.get("category_slug", ""))
            action = compose(category, merchant, trigger, trigger_id)
            if action is None:
                continue
            suppression_id = (merchant_id, action["suppression_key"])
            if suppression_id in sent:
                continue

            conversation_id = f"conv_{uuid.uuid4().hex}"
            conversations[conversation_id] = {
                "mid": merchant_id,
                "tid": trigger_id,
                "ended": False,
                "replies": {},
                "delivered": False,
            }
            sent.add(suppression_id)
            actions.append(
                {
                    **action,
                    "conversation_id": conversation_id,
                    "merchant_id": merchant_id,
                    "customer_id": None,
                    "trigger_id": trigger_id,
                }
            )
            if len(actions) >= 20:
                break

    return {"actions": actions}


@app.post("/v1/reply")
async def reply(request: Request) -> Any:
    body = await read_json(request)
    if body is None:
        return invalid_request("invalid_request")

    conversation_id = body.get("conversation_id")
    merchant_id = body.get("merchant_id")
    message = body.get("message")
    turn_number = body.get("turn_number")
    if (
        not isinstance(conversation_id, str)
        or not conversation_id
        or not isinstance(merchant_id, str)
        or not merchant_id
        or not isinstance(message, str)
        or not message.strip()
        or type(turn_number) is not int
        or turn_number < 1
    ):
        return invalid_request("invalid_reply")

    low = message.strip().casefold()
    with lock:
        conversation = conversations.get(conversation_id)
        if not conversation or conversation["mid"] != merchant_id:
            return {"action": "end", "rationale": "Unknown conversation or merchant mismatch"}
        if turn_number in conversation["replies"]:
            return conversation["replies"][turn_number]

        def finish(action: dict[str, Any]) -> dict[str, Any]:
            conversation["replies"][turn_number] = action
            if action["action"] == "end":
                conversation["ended"] = True
            return action

        def end(reason: str) -> dict[str, Any]:
            return finish({"action": "end", "rationale": reason})

        if conversation["ended"]:
            return end("Conversation already closed")
        if re.search(r"\b(stop|unsubscribe|opt out|do not message|don.t message)\b", low):
            opted_out.add(merchant_id)
            return end("Opt-out respected")
        if re.search(r"not interested|no thanks|no thank you|not relevant|^no[.! ]*$", low):
            return end("Merchant declined")
        if any(
            phrase in low
            for phrase in (
                "thank you for contacting",
                "thanks for contacting",
                "automated reply",
                "business hours",
                "we will get back",
                "we are currently unavailable",
            )
        ):
            return end("Likely automated business reply; avoid a loop")
        if any(word in low for word in ("later", "busy", "tomorrow", "not now")):
            return finish({"action": "wait", "wait_seconds": 1800, "rationale": "Merchant requested time"})

        trigger = get_context("trigger", conversation["tid"])
        merchant = get_context("merchant", merchant_id)
        category = get_context("category", merchant.get("category_slug", ""))
        payload = trigger.get("payload")
        digest = category.get("digest")
        item = None
        if isinstance(payload, dict) and isinstance(digest, list):
            item = next(
                (
                    candidate
                    for candidate in digest
                    if isinstance(candidate, dict)
                    and candidate.get("id") == payload.get("top_item_id")
                ),
                None,
            )
        if not item or not isinstance(item.get("title"), str) or not item.get("title"):
            return end("Digest no longer available in current context")

        summary = item.get("summary")
        if not isinstance(summary, str) or not summary.strip():
            summary = item["title"]
        if conversation["delivered"] and re.search(r"^(thanks|thank you|ok|okay|great)[.! ]*$", low):
            return end("Takeaway delivered and acknowledged")
        if any(word in low for word in ("link", "url", "abstract", "full paper", "source")):
            source = item.get("source")
            if not isinstance(source, str) or not source.strip():
                return end("Source no longer available in current context")
            response_body = f"Source: {source.strip()}. {summary.strip()}"
            url = item.get("url")
            if isinstance(url, str) and url.strip():
                response_body += f" {url.strip()}"
            else:
                response_body += " The supplied digest does not include a full-paper link."
        elif re.search(r"\b(yes|sure|send|share|please|how|takeaway|tell|details|interested)\b", low):
            actionable = item.get("actionable")
            if not isinstance(actionable, str) or not actionable.strip():
                actionable = "Review the finding for relevance to your business."
            source = item.get("source")
            citation = f" — {source.strip()}." if isinstance(source, str) and source.strip() else ""
            response_body = f"{summary.strip()} Practical takeaway: {actionable.strip()}{citation}"
        else:
            response_body = "I can share the supplied research summary and its practical takeaway. Which would help you?"

        conversation["delivered"] = True
        return finish(
            {
                "action": "send",
                "body": response_body,
                "cta": "none" if not response_body.endswith("?") else "open_ended",
                "rationale": "Responded using the latest category digest without inventing external actions or links",
            }
        )
