"""SafeToCall MCP server (stdio).

One read-only tool, ``check_contract_before_send(chain_id, address)``, that calls the SafeToCall HTTP API
(default https://safetocall.xyz) and returns its JSON answer: verdict ``no_flags_found`` | ``caution`` | ``stop``,
a reason, ``not_checked[]`` and the facts. ``no_flags_found`` is never a safety guarantee.

Configuration (environment variables, all optional):
  SAFETOCALL_API              API base URL (default https://safetocall.xyz)
  SAFETOCALL_PAYER_KEY_FILE   path to a JSON file {"private_key": "0x..."} of a DEDICATED low-balance key.
                              Used to sign the free-tier header; with SAFETOCALL_PAY=1 also to pay over x402.
  SAFETOCALL_PAY              "1" allows paying per call over x402 (default: off -> HTTP 402 is returned as data)
  SAFETOCALL_MAX_PRICE_USDC   refuse to pay more than this per call (default 0.10; USDC, 6 decimals)
  SAFETOCALL_PAYMENT_NETWORKS CAIP-2 networks allowed for payment (default eip155:8453,eip155:84532)

The server never asks for, stores, logs or prints keys or seed phrases, and never signs or sends transactions
other than an x402 payment authorization when SAFETOCALL_PAY=1.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from safetocall import signature_check
from safetocall._verify import loads, loads_whole, said_in_response, stop_in_response

__all__ = ["TOOL_DESCRIPTION", "TOOL_NAME", "check_contract_before_send", "main", "mcp"]

DEFAULT_API = "https://safetocall.xyz"
SUPPORTED_CHAIN_IDS = (1, 8453, 42161, 10, 137, 56, 4663)  # 4663 = Robinhood Chain (0.1.2)
FREE_TIER_HEADER = "X-SafeToCall-Free"
FREE_MSG = "SafeToCall free tier|{address}|{day}"
# A known contract answers in under 2 s (warm p95); a brand-new contract or token can take up to ~25 s.
# The limit is for the whole answer. A paid call has it per read: it is not cut off after the payment.
TIMEOUT_SECONDS = 60.0
TIMEOUT = {"error": "timeout: no verdict (a brand-new contract can take up to ~25 s); try again"}
PARTIAL_NOTE = "the check had not finished: this is not a finished verdict; call again in a few seconds"

# Added to a result without a usable verdict when a part of the response says caution.
SAYS_CAUTION = {
    "says": "caution",
    "says_note": "a part of the response says caution; treat this at least as a caution",
}

TOOL_NAME = "check_contract_before_send"
# Same text as the remote MCP at https://safetocall.xyz/mcp.
TOOL_DESCRIPTION = (
    "Read-only check of a smart contract (Ethereum, Base, Arbitrum, Optimism, Polygon, BSC). Returns a verdict "
    "(no_flags_found / caution / stop; not a safety guarantee), a reason, not_checked[], and facts: proxy and "
    "implementation, last code change, queued timelock changes with ETA, who can change it, and for tokens owner "
    "powers, liquidity and a simulated buy/sell. Signed, with block and evidence links. Useful before a "
    "transaction to an unfamiliar or recently changed contract."
)
assert len(TOOL_DESCRIPTION) <= 500, len(TOOL_DESCRIPTION)

ADDR = re.compile(r"^0x[0-9a-fA-F]{40}$")
logging.getLogger("httpx").setLevel(logging.WARNING)

mcp = FastMCP("safetocall")


def _api() -> str:
    return os.environ.get("SAFETOCALL_API", DEFAULT_API).rstrip("/")


def _key() -> str | None:
    path = os.environ.get("SAFETOCALL_PAYER_KEY_FILE")
    if not path:
        return None
    try:
        return loads(Path(path).read_text(encoding="utf-8"))["private_key"]
    except Exception:  # noqa: BLE001 - never echo the file content
        return None


def _pay_allowed() -> bool:
    return os.environ.get("SAFETOCALL_PAY", "").strip() == "1"


def _max_atomic() -> int | None:
    """The price limit in atomic units. None when the value is not a number from 0 up: then nothing is paid."""
    raw = os.environ.get("SAFETOCALL_MAX_PRICE_USDC", "").strip() or "0.10"
    try:
        limit = int(Decimal(raw) * 1_000_000)
    except (ArithmeticError, ValueError):
        return None
    return limit if limit >= 0 else None


def _networks() -> set[str]:
    raw = os.environ.get("SAFETOCALL_PAYMENT_NETWORKS", "eip155:8453,eip155:84532")
    return {n.strip() for n in raw.split(",") if n.strip()}


def sign_free_tier(private_key: str, day: str | None = None) -> str:
    """Value of the X-SafeToCall-Free header, signed with the caller's own key (EIP-191)."""
    from eth_account import Account
    from eth_account.messages import encode_defunct

    acct = Account.from_key(private_key)
    day = day or time.strftime("%Y-%m-%d", time.gmtime())
    sig = Account.sign_message(encode_defunct(text=FREE_MSG.format(address=acct.address, day=day)), private_key)
    return f"{acct.address}:{day}:0x{bytes(sig.signature).hex().removeprefix('0x')}"


def _decode_402(r: httpx.Response) -> Any:
    req = r.headers.get("payment-required")
    if not req:
        return None
    try:
        return loads(base64.b64decode(req))
    except Exception:  # noqa: BLE001
        return None


async def _check(chain_id: int, address: str) -> dict:
    try:
        chain_id = int(chain_id)
    except (TypeError, ValueError):
        return {"error": "chain_id must be an integer"}
    if chain_id not in SUPPORTED_CHAIN_IDS:
        return {"error": f"unsupported chain_id {chain_id}; supported: {list(SUPPORTED_CHAIN_IDS)}"}
    if not isinstance(address, str) or not ADDR.fullmatch(address):
        return {"error": "address must be 0x followed by 40 hex characters"}
    path = f"/v1/contract/{chain_id}/{address}"
    key = _key()
    headers = {"user-agent": "safetocall-mcp/0.2.0"}
    try:
        async with httpx.AsyncClient(base_url=_api(), timeout=TIMEOUT_SECONDS, follow_redirects=False) as c:
            if key:
                headers[FREE_TIER_HEADER] = sign_free_tier(key)
            r = await asyncio.wait_for(c.get(path, headers=headers), TIMEOUT_SECONDS)
    except (httpx.TimeoutException, asyncio.TimeoutError):
        return dict(TIMEOUT)
    except httpx.HTTPError as e:
        return {"error": f"network error: {type(e).__name__}"}
    if r.status_code != 402 or stop_in_response(r.text, 402):
        return _shown(r, chain_id, address)
    if not (key and _pay_allowed()):
        return {
            "error": "payment required (x402)",
            "payment_required": _decode_402(r),
            "note": "no payment was made. Set SAFETOCALL_PAYER_KEY_FILE and SAFETOCALL_PAY=1 to pay per call, "
            "or use the free remote MCP at https://safetocall.xyz/mcp",
            **_says_caution(r.text, 402),
        }
    return await _paid(path, key, headers, chain_id, address)


def _unfinished(answer: dict) -> bool:
    return answer.get("complete", True) is not True or bool(answer.get("pending"))


def _says_caution(text: str, status: int | None = None) -> dict:
    return dict(SAYS_CAUTION) if said_in_response(text, status)[0] == "caution" else {}


def _malformed(answer: dict) -> str | None:
    """Why the verdict of an answer is not used, or None. A stop always stays a stop."""
    verdict, not_checked, token = answer.get("verdict"), answer.get("not_checked"), answer.get("token")
    if verdict == "stop":
        return None
    if verdict not in ("no_flags_found", "caution"):
        return "the verdict is missing or not one of no_flags_found, caution and stop"
    if not isinstance(not_checked, list) or not not_checked:
        return "not_checked is missing or empty"
    if not all(isinstance(item, str) for item in not_checked):
        return "not_checked is not a list of texts"
    if verdict == "no_flags_found" and _unfinished(answer):
        return "a check that had not finished cannot say no_flags_found"
    if verdict == "no_flags_found" and isinstance(token, dict) and token.get("checks_passed") is not True:
        return "no_flags_found for a token without token.checks_passed true"
    return None


def _shown(r: httpx.Response, chain_id: int, address: str) -> dict:
    """The answer with ``signature_check``: is it signed by the service, unchanged, for this address, and how old.
    A stop is shown whatever the status of the response; an answer of a check that had not finished is marked. A
    caution in another part of the response is kept when there is no verdict that can be used."""
    answer = stop_in_response(r.text, r.status_code)
    if answer is None:
        if r.status_code != 200:
            said = _says_caution(r.text, r.status_code)
            return {"error": f"HTTP {r.status_code}", "detail": r.text[:500], **said}
        try:
            answer = loads_whole(r.text)
        except ValueError:
            answer = None
        if not isinstance(answer, dict):
            return {"error": "the service sent no readable answer: no verdict", **_says_caution(r.text)}
    shown = {**answer, "signature_check": signature_check(answer, chain_id, address)}
    said = _says_caution(json.dumps(answer))  # also when only the signed text says it
    if _unfinished(answer):
        shown.update(partial=True, partial_note=PARTIAL_NOTE)
    why = _malformed(answer)
    if not why and said and answer["verdict"] == "no_flags_found" and not shown["signature_check"]["usable"]:
        why = "another part of the answer says caution"
    if why:
        shown.update(verdict=None, verdict_as_returned=answer.get("verdict"), malformed=why, **said)
    return shown


async def _paid(path: str, key: str, headers: dict, chain_id: int, address: str) -> dict:
    max_atomic, networks = _max_atomic(), _networks()
    if max_atomic is None:
        return {"error": "payment not made: SAFETOCALL_MAX_PRICE_USDC is not a number, for example 0.05"}
    try:
        from eth_account import Account
        from x402 import x402Client
        from x402.http.clients.httpx import x402_httpx_transport
        from x402.mechanisms.evm import EthAccountSigner
        from x402.mechanisms.evm.exact import ExactEvmScheme
        from x402.schemas.hooks import AbortResult
    except ImportError:
        return {"error": "payment needs the 'pay' extra: pip install 'safetocall-mcp[pay]'"}

    def guard(ctx: Any) -> Any:
        req = ctx.selected_requirements
        network = str(getattr(req, "network", ""))
        amount = int(getattr(req, "amount", None) or getattr(req, "max_amount_required", 0) or 0)
        if network not in networks:
            return AbortResult(reason=f"network {network} not in SAFETOCALL_PAYMENT_NETWORKS")
        if amount > max_atomic:
            return AbortResult(reason=f"price {amount} > SAFETOCALL_MAX_PRICE_USDC ({max_atomic} atomic units)")
        return None

    xc = x402Client()
    xc.register("eip155:*", ExactEvmScheme(signer=EthAccountSigner(Account.from_key(key))))
    xc.on_before_payment_creation(guard)
    headers = {k: v for k, v in headers.items() if k != FREE_TIER_HEADER}
    try:
        async with httpx.AsyncClient(
            base_url=_api(), timeout=TIMEOUT_SECONDS, follow_redirects=False, transport=x402_httpx_transport(xc)
        ) as c:
            r = await c.get(path, headers=headers)
    except httpx.TimeoutException:
        return {"error": "timeout: no verdict; a 503 or timeout is not charged by the service"}
    except Exception as e:  # noqa: BLE001 - payment aborted by the guard or failed
        return {"error": f"payment not made: {e}"[:500]}
    return _shown(r, chain_id, address)


ANN = ToolAnnotations(
    title="Check contract before sending",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
)


@mcp.tool(name=TOOL_NAME, description=TOOL_DESCRIPTION, annotations=ANN)
async def check_contract_before_send(chain_id: int, address: str) -> dict:
    """chain_id: EVM chain id (1 Ethereum, 8453 Base, 42161 Arbitrum, 10 Optimism, 137 Polygon, 56 BSC).
    address: contract address, 0x + 40 hex."""
    return await _check(chain_id, address)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
