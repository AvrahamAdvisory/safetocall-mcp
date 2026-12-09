"""Offline tests for the SafeToCall stdio MCP server (HTTP is mocked; no network, no payment)."""

from __future__ import annotations

import base64
import json
import os
import re

import httpx
import pytest
from eth_account import Account
from eth_account.messages import encode_defunct

from safetocall_mcp import server

USDC_BASE = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
ANSWER = {"schema": "safetocall/v0.2", "verdict": "no_flags_found", "reason": "r", "not_checked": ["x"]}
REQ = {"x402Version": 2, "accepts": [{"scheme": "exact", "network": "eip155:84532", "amount": "20000"}]}


@pytest.fixture
def calls(monkeypatch):
    seen: list[httpx.Request] = []
    state = {"status": 200}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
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
    [(8453, "0x123", "address"), (999, USDC_BASE, "unsupported"), ("x", USDC_BASE, "integer")],
)
async def test_bad_input_no_http(calls, chain, addr, msg):
    seen, _ = calls
    out = await server.check_contract_before_send(chain, addr)
    assert msg in out["error"] and not seen


async def test_answer_passthrough_default_api(calls):
    seen, _ = calls
    out = await server.check_contract_before_send(8453, USDC_BASE)
    assert out == ANSWER
    assert str(seen[0].url) == f"https://safetocall.xyz/v1/contract/8453/{USDC_BASE}"
    assert server.FREE_TIER_HEADER not in seen[0].headers


async def test_402_without_key_is_data_not_payment(calls):
    _, state = calls
    state["status"] = 402
    out = await server.check_contract_before_send(8453, USDC_BASE)
    assert out["error"] == "payment required (x402)" and out["payment_required"] == REQ
    assert "no payment was made" in out["note"]


async def test_key_signs_free_tier_and_still_no_payment_without_opt_in(calls, tmp_path, monkeypatch):
    seen, state = calls
    acct = Account.create()
    kf = tmp_path / "k.json"
    kf.write_text(json.dumps({"private_key": acct.key.hex()}), encoding="utf-8")
    monkeypatch.setenv("SAFETOCALL_PAYER_KEY_FILE", str(kf))
    state["status"] = 402
    out = await server.check_contract_before_send(1, USDC_BASE)
    assert out["error"] == "payment required (x402)"
    addr, day, sig = seen[0].headers[server.FREE_TIER_HEADER].split(":")
    assert addr == acct.address and re.fullmatch(r"\d{4}-\d{2}-\d{2}", day)
    msg = encode_defunct(text=server.FREE_MSG.format(address=addr, day=day))
    assert Account.recover_message(msg, signature=sig) == acct.address
    assert len(seen) == 1


async def test_other_http_status_is_error(calls):
    _, state = calls
    state["status"] = 503
    out = await server.check_contract_before_send(10, USDC_BASE)
    assert out["error"] == "HTTP 503"


def test_payment_limits(monkeypatch):
    monkeypatch.delenv("SAFETOCALL_MAX_PRICE_USDC", raising=False)
    assert server._max_atomic() == 100_000
    monkeypatch.setenv("SAFETOCALL_MAX_PRICE_USDC", "0.05")
    assert server._max_atomic() == 50_000
    monkeypatch.setenv("SAFETOCALL_MAX_PRICE_USDC", "bad")
    assert server._max_atomic() == 100_000
    monkeypatch.delenv("SAFETOCALL_PAYMENT_NETWORKS", raising=False)
    assert server._networks() == {"eip155:8453", "eip155:84532"}


@pytest.mark.live
@pytest.mark.skipif(os.environ.get("SAFETOCALL_LIVE") != "1", reason="set SAFETOCALL_LIVE=1")
async def test_live_without_key_returns_402_data(monkeypatch):
    for v in ("SAFETOCALL_PAYER_KEY_FILE", "SAFETOCALL_PAY"):
        monkeypatch.delenv(v, raising=False)
    out = await server.check_contract_before_send(8453, USDC_BASE)
    assert out.get("error") == "payment required (x402)", out
    assert out["payment_required"]["accepts"], out
