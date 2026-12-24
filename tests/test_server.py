"""Offline tests for the SafeToCall stdio MCP server (HTTP is mocked; no network, no payment)."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
from eth_account import Account
from eth_account.messages import encode_defunct

from safetocall_mcp import server

# invented addresses: no answer in these tests is about a real contract
CONTRACT = "0x" + "5" * 40
OTHER = "0x" + "6" * 40
TEST_SIGNER = "0x9fF8a160BA4B15d301Fd93bFB1471C6d208ECeDa"
ANSWER = {"schema": "safetocall/v0.2", "verdict": "no_flags_found", "reason": "r", "not_checked": ["x"]}
ANSWER_OK = dict(ANSWER)
REQ = {"x402Version": 2, "accepts": [{"scheme": "exact", "network": "eip155:84532", "amount": "20000"}]}


@pytest.fixture
def calls(monkeypatch):
    seen: list[httpx.Request] = []
    state = {"status": 200}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if "respond" in state:
            return state["respond"](request)
        if state["status"] == 402:
            hdr = base64.b64encode(json.dumps(REQ).encode()).decode()
            return httpx.Response(402, headers={"payment-required": hdr})
        if state["status"] == 200:
            return httpx.Response(200, json=ANSWER)
        return httpx.Response(state["status"], text="boom")

    real = httpx.AsyncClient

    def factory(*a, **kw):
        kw["transport"] = httpx.MockTransport(handler)
        return real(*a, **kw)

    monkeypatch.setattr(server.httpx, "AsyncClient", factory)
    for v in ("SAFETOCALL_PAYER_KEY_FILE", "SAFETOCALL_PAY", "SAFETOCALL_API"):
        monkeypatch.delenv(v, raising=False)
    return seen, state


async def test_one_tool_neutral_description():
    tools = await server.mcp.list_tools()
    assert [t.name for t in tools] == ["check_contract_before_send"]
    t = tools[0]
    assert t.description == server.TOOL_DESCRIPTION
    assert not re.search(r"\bsafe\b", t.description, re.I)
    assert t.annotations.readOnlyHint is True and t.annotations.destructiveHint is False
    assert set(t.inputSchema["required"]) == {"chain_id", "address"}


@pytest.mark.parametrize(
    "chain,addr,msg",
    [(8453, "0x123", "address"), (999, CONTRACT, "unsupported"), ("x", CONTRACT, "integer")],
)
async def test_bad_input_no_http(calls, chain, addr, msg):
    seen, _ = calls
    out = await server.check_contract_before_send(chain, addr)
    assert msg in out["error"] and not seen


async def test_answer_passthrough_default_api(calls):
    seen, _ = calls
    out = await server.check_contract_before_send(8453, CONTRACT)
    check = out.pop("signature_check")  # new in 0.2.0; the rest is unchanged
    assert out == ANSWER and check["valid"] is False and "signature" in check["note"]
    assert str(seen[0].url) == f"https://safetocall.xyz/v1/contract/8453/{CONTRACT}"
    assert server.FREE_TIER_HEADER not in seen[0].headers


async def test_402_without_key_is_data_not_payment(calls):
    _, state = calls
    state["status"] = 402
    out = await server.check_contract_before_send(8453, CONTRACT)
    assert out["error"] == "payment required (x402)" and out["payment_required"] == REQ
    assert "no payment was made" in out["note"]


async def test_key_signs_free_tier_and_still_no_payment_without_opt_in(calls, tmp_path, monkeypatch):
    seen, state = calls
    acct = Account.create()
    kf = tmp_path / "k.json"
    kf.write_text(json.dumps({"private_key": acct.key.hex()}), encoding="utf-8")
    monkeypatch.setenv("SAFETOCALL_PAYER_KEY_FILE", str(kf))
    state["status"] = 402
    out = await server.check_contract_before_send(1, CONTRACT)
    assert out["error"] == "payment required (x402)"
    addr, day, sig = seen[0].headers[server.FREE_TIER_HEADER].split(":")
    assert addr == acct.address and re.fullmatch(r"\d{4}-\d{2}-\d{2}", day)
    msg = encode_defunct(text=server.FREE_MSG.format(address=addr, day=day))
    assert Account.recover_message(msg, signature=sig) == acct.address
    assert len(seen) == 1


async def test_other_http_status_is_error(calls):
    _, state = calls
    state["status"] = 503
    out = await server.check_contract_before_send(10, CONTRACT)
    assert out["error"] == "HTTP 503"


def test_payment_limits(monkeypatch):
    monkeypatch.delenv("SAFETOCALL_MAX_PRICE_USDC", raising=False)
    assert server._max_atomic() == 100_000
    monkeypatch.setenv("SAFETOCALL_MAX_PRICE_USDC", "0.05")
    assert server._max_atomic() == 50_000
    monkeypatch.setenv("SAFETOCALL_MAX_PRICE_USDC", "")
    assert server._max_atomic() == 100_000
    for unknown in ("bad", "0,05", "NaN", "Infinity", "-1", "$0.05"):
        monkeypatch.setenv("SAFETOCALL_MAX_PRICE_USDC", unknown)
        assert server._max_atomic() is None
    monkeypatch.delenv("SAFETOCALL_PAYMENT_NETWORKS", raising=False)
    assert server._networks() == {"eip155:8453", "eip155:84532"}


@pytest.mark.live
@pytest.mark.skipif(os.environ.get("SAFETOCALL_LIVE") != "1", reason="set SAFETOCALL_LIVE=1")
async def test_live_without_key_returns_402_data(monkeypatch):
    for v in ("SAFETOCALL_PAYER_KEY_FILE", "SAFETOCALL_PAY"):
        monkeypatch.delenv(v, raising=False)
    out = await server.check_contract_before_send(8453, CONTRACT)
    assert out.get("error") == "payment required (x402)", out
    assert out["payment_required"]["accepts"], out


async def test_chain_4663_is_asked_not_refused(calls):
    """Robinhood Chain (4663) is in the API's /v1/health supported_chain_ids since 2026-12-13 (0.1.2)."""
    seen, _ = calls
    assert server.SUPPORTED_CHAIN_IDS == (1, 8453, 42161, 10, 137, 56, 4663)
    out = await server.check_contract_before_send(4663, CONTRACT)
    check = out.pop("signature_check")  # new in 0.2.0; the rest is unchanged
    assert out == ANSWER and check["valid"] is False and "signature" in check["note"]
    assert str(seen[0].url) == f"https://safetocall.xyz/v1/contract/4663/{CONTRACT}"


def test_version_is_0_2_0():
    import safetocall_mcp

    assert safetocall_mcp.__version__ == "0.2.0"


def recorded_answer() -> dict:
    """An invented answer signed with a test key: no real contract is described."""
    return json.loads((Path(__file__).parent / "signed_answer.json").read_text(encoding="utf-8"))


@pytest.fixture
def own_signer(monkeypatch):
    monkeypatch.setattr("safetocall._trust.SAFETOCALL_SIGNER", TEST_SIGNER)


async def test_signature_check_says_usable_old_changed_or_for_another_address(calls, own_signer, monkeypatch):
    recorded = recorded_answer()
    chain_id, address = recorded["query"]["chain_id"], recorded["query"]["address"]
    signed_at = json.loads(recorded["signature"]["message"])["signed_at"]
    at = datetime.fromisoformat(signed_at[:-1]).replace(tzinfo=timezone.utc).timestamp()
    body = dict(recorded)
    monkeypatch.setitem(globals(), "ANSWER", body)

    async def check(to: str = address, after: float = 3) -> dict:
        monkeypatch.setattr("safetocall._trust.time.time", lambda: at + after)
        out = await server.check_contract_before_send(chain_id, to)
        assert out["verdict"] == recorded["verdict"]  # shown as it came; signature_check says what it is worth
        return out["signature_check"]

    fresh = await check()
    assert fresh["usable"] is True and fresh["valid"] is True and fresh["age_seconds"] == 3
    old = await check(after=3600)  # genuine, and too old for a decision
    assert old["usable"] is False and old["valid"] is True and "3600 s ago" in old["note"]
    assert address != OTHER
    other = await check(OTHER)  # genuine, and about another address than the one that was asked
    assert other["usable"] is False and other["valid"] is True and "another address" in other["note"]
    body["reason"] = "changed after signing"
    changed = await check()
    assert changed["usable"] is False and changed["valid"] is False


async def test_an_answer_signed_by_another_key_is_not_usable(calls, monkeypatch):
    recorded = recorded_answer()  # signed with the test key, not with the key of the service
    monkeypatch.setitem(globals(), "ANSWER", recorded)
    out = await server.check_contract_before_send(recorded["query"]["chain_id"], recorded["query"]["address"])
    assert out["signature_check"]["usable"] is False and out["signature_check"]["valid"] is False


@pytest.mark.parametrize(
    "unfinished", [{"complete": False}, {"complete": "false"}, {"pending": {"retry_after_s": 3}}]
)
async def test_an_unfinished_check_is_marked_and_never_no_flags_found(calls, monkeypatch, unfinished):
    for verdict in ("no_flags_found", "caution", "stop"):
        monkeypatch.setitem(globals(), "ANSWER", {**ANSWER_OK, "verdict": verdict, **unfinished})
        out = await server.check_contract_before_send(8453, CONTRACT)
        assert out["partial"] is True and "not a finished verdict" in out["partial_note"]
        if verdict == "no_flags_found":
            assert out["verdict"] is None and out["verdict_as_returned"] == "no_flags_found"
        else:
            assert out["verdict"] == verdict


@pytest.mark.parametrize(
    "change",
    [
        {"verdict": "safe"},
        {"verdict": "No_flags_found"},
        {"verdict": ["no_flags_found"]},
        {"verdict": None},
        {"not_checked": []},
        {"not_checked": "logic bugs"},
        {"not_checked": [1]},
        {"not_checked": ["logic bugs", None]},
        {"verdict": "caution", "not_checked": [["logic bugs"]]},
        {"verdict": "caution", "not_checked": None},
        {"token": {"checks_passed": False}},
        {"token": {"checks_passed": "true"}},
    ],
)
async def test_a_malformed_answer_has_no_verdict(calls, monkeypatch, change):
    monkeypatch.setitem(globals(), "ANSWER", {**ANSWER_OK, **change})
    out = await server.check_contract_before_send(8453, CONTRACT)
    assert out["verdict"] is None and out["malformed"]
    assert out["verdict_as_returned"] == {**ANSWER_OK, **change}["verdict"]
    assert out.get("says") == ("caution" if change.get("verdict") == "caution" else None)
    monkeypatch.setitem(globals(), "ANSWER", {**ANSWER_OK, **change, "verdict": "stop"})
    out = await server.check_contract_before_send(8453, CONTRACT)
    assert out["verdict"] == "stop" and "malformed" not in out


@pytest.mark.parametrize("status", [200, 402, 429, 500, 503])
async def test_a_stop_is_shown_whatever_the_status(calls, status):
    _, state = calls
    state["respond"] = lambda request: httpx.Response(status, json={**ANSWER_OK, "verdict": "stop"})
    out = await server.check_contract_before_send(8453, CONTRACT)
    assert out["verdict"] == "stop" and "error" not in out and out["signature_check"]["usable"] is False
    state["respond"] = lambda request: httpx.Response(status, json=ANSWER_OK)
    out = await server.check_contract_before_send(8453, CONTRACT)
    assert ("verdict" in out) is (status == 200)  # an error never shows a calmer verdict


async def test_a_redirect_is_not_followed(calls, tmp_path, monkeypatch):
    seen, state = calls
    kf = tmp_path / "k.json"
    kf.write_text(json.dumps({"private_key": Account.create().key.hex()}), encoding="utf-8")
    monkeypatch.setenv("SAFETOCALL_PAYER_KEY_FILE", str(kf))

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.host != "safetocall.xyz":
            return httpx.Response(200, json=ANSWER_OK)
        return httpx.Response(302, headers={"location": "https://other.test/x"})

    state["respond"] = respond
    out = await server.check_contract_before_send(8453, CONTRACT)
    assert out["error"] == "HTTP 302" and "verdict" not in out
    assert [r.url.host for r in seen] == ["safetocall.xyz"]


async def test_the_time_limit_covers_the_whole_answer(calls, monkeypatch):
    _, state = calls
    text = json.dumps(ANSWER_OK).encode()

    class Slow(httpx.AsyncByteStream):
        async def __aiter__(self):
            for i in range(len(text)):
                await asyncio.sleep(0.05)  # each read is quick, the whole answer is not
                yield text[i : i + 1]

    state["respond"] = lambda request: httpx.Response(200, stream=Slow())
    monkeypatch.setattr(server, "TIMEOUT_SECONDS", 0.5)
    started = time.monotonic()
    out = await server.check_contract_before_send(8453, CONTRACT)
    assert "timeout" in out["error"] and "verdict" not in out
    assert time.monotonic() - started < 2.5


async def test_a_very_deep_answer_is_an_error_not_a_crash(calls):
    _, state = calls
    deep = "[" * 200_000 + "]" * 200_000
    head = json.dumps(ANSWER_OK)[:-1]
    header = base64.b64encode(deep.encode()).decode()
    for text in (deep, f'{head}, "x": {deep}}}'):
        for status in (200, 503):
            state["respond"] = lambda request, s=status, t=text: httpx.Response(s, text=t)
            out = await server.check_contract_before_send(8453, CONTRACT)
            assert "error" in out and "verdict" not in out
    state["respond"] = lambda request: httpx.Response(402, headers={"payment-required": header})
    out = await server.check_contract_before_send(8453, CONTRACT)
    assert out["error"] == "payment required (x402)" and out["payment_required"] is None


async def test_an_address_with_a_line_end_is_refused(calls):
    seen, _ = calls
    for bad in (CONTRACT + "\n", " " + CONTRACT, None, 5):
        assert "address" in (await server._check(8453, bad))["error"]
    assert not seen


async def test_an_unreadable_answer_is_an_error_without_a_verdict(calls, monkeypatch):
    monkeypatch.setitem(globals(), "ANSWER", ["not", "an", "answer"])
    out = await server.check_contract_before_send(8453, CONTRACT)
    assert "error" in out and "verdict" not in out


async def test_a_price_limit_that_is_not_a_number_means_that_nothing_is_paid(calls, tmp_path, monkeypatch):
    seen, state = calls
    kf = tmp_path / "k.json"
    kf.write_text(json.dumps({"private_key": Account.create().key.hex()}), encoding="utf-8")
    monkeypatch.setenv("SAFETOCALL_PAYER_KEY_FILE", str(kf))
    monkeypatch.setenv("SAFETOCALL_PAY", "1")
    monkeypatch.setenv("SAFETOCALL_MAX_PRICE_USDC", "0,02")
    state["status"] = 402
    out = await server.check_contract_before_send(8453, CONTRACT)
    assert "payment not made" in out["error"] and "SAFETOCALL_MAX_PRICE_USDC" in out["error"]
    assert len(seen) == 1 and "verdict" not in out


@pytest.mark.parametrize("status", [200, 402, 429, 500, 503])
@pytest.mark.parametrize("shape", ["list", "text in text", "byte order mark", "error message", "one answer"])
async def test_one_response_holds_one_answer(calls, status, shape):
    _, state = calls

    async def ask(verdict: str) -> dict:
        answer = json.dumps({**ANSWER_OK, "verdict": verdict})
        body = {
            "list": f"[{answer}]",
            "text in text": json.dumps(answer),
            "byte order mark": "\ufeff" + answer,
            "error message": json.dumps({"error": {"code": 1, "message": answer}}),
            "one answer": answer,
        }[shape]
        state["respond"] = lambda request: httpx.Response(status, text=body)
        return await server.check_contract_before_send(8453, CONTRACT)

    assert (await ask("stop"))["verdict"] == "stop"
    out = await ask("caution")
    if status == 200 and shape == "one answer":
        assert out["verdict"] == "caution" and "says" not in out
    else:
        assert out.get("verdict") is None and out["says"] == "caution" and "at least" in out["says_note"]
        out = await ask("no_flags_found")
        assert out.get("verdict") is None and "says" not in out


async def test_a_caution_under_a_name_that_is_there_twice(calls):
    """JSON readers keep the last of two equal names; the first one counts too."""
    _, state = calls
    text = '{"verdict": "caution", ' + json.dumps(ANSWER_OK)[1:]
    state["respond"] = lambda request: httpx.Response(200, text=text)
    out = await server.check_contract_before_send(8453, CONTRACT)
    assert "error" in out and out.get("verdict") is None and out["says"] == "caution"
    text = '{"reason": "caution", ' + json.dumps(ANSWER_OK)[1:]  # any other name: read as before
    assert (await server.check_contract_before_send(8453, CONTRACT))["verdict"] == "no_flags_found"


@pytest.mark.parametrize("written", ["STOP", " stop ", "Stop.", ["stop"]])
async def test_a_stop_in_another_spelling_is_a_stop(calls, monkeypatch, written):
    monkeypatch.setitem(globals(), "ANSWER", {**ANSWER_OK, "verdict": written})
    assert (await server.check_contract_before_send(8453, CONTRACT))["verdict"] == "stop"


async def test_the_signed_text_counts_too(calls, monkeypatch):
    async def ask(outer: str, signed: str) -> dict:
        body = {**ANSWER_OK, "verdict": outer, "signature": {"message": json.dumps({"verdict": signed})}}
        monkeypatch.setitem(globals(), "ANSWER", body)
        return await server.check_contract_before_send(8453, CONTRACT)

    assert (await ask("no_flags_found", "stop"))["verdict"] == "stop"
    held = await ask("no_flags_found", "caution")
    assert (
        held["verdict"] is None and held["verdict_as_returned"] == "no_flags_found" and held["says"] == "caution"
    )
    assert (await ask("caution", "caution"))["verdict"] == "caution"
    clean = await ask("no_flags_found", "no_flags_found")
    assert clean["verdict"] == "no_flags_found" and "says" not in clean


async def test_the_example_answer_in_a_price_offer_is_not_an_answer(calls):
    _, state = calls
    example = {"output": {"example": {**ANSWER_OK, "verdict": "stop"}}}
    offer = {
        "accepts": [{"scheme": "exact", "outputSchema": example}],
        "extensions": {"bazaar": {"info": example}},
    }
    state["respond"] = lambda request: httpx.Response(402, json=offer)
    out = await server.check_contract_before_send(8453, CONTRACT)
    assert out["error"] == "payment required (x402)" and "verdict" not in out and "says" not in out


async def test_a_long_text_of_quotes_is_read_in_linear_time(calls):
    _, state = calls
    state["respond"] = lambda request: httpx.Response(200, text='{"x": "' + '\\"' * 40_000)
    started = time.monotonic()
    out = await server.check_contract_before_send(8453, CONTRACT)
    assert "error" in out and "verdict" not in out and time.monotonic() - started < 1.5
