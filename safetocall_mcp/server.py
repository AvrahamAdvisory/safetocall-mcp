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

import base64
import json
import logging
import os
import re
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

__all__ = ["TOOL_DESCRIPTION", "TOOL_NAME", "check_contract_before_send", "main", "mcp"]

DEFAULT_API = "https://safetocall.xyz"
SUPPORTED_CHAIN_IDS = (1, 8453, 42161, 10, 137, 56)
FREE_TIER_HEADER = "X-SafeToCall-Free"
FREE_MSG = "SafeToCall free tier|{address}|{day}"
# A known contract answers in under 2 s (warm p95); a brand-new contract or token can take up to ~25 s.
TIMEOUT_SECONDS = 60.0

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
        return json.loads(Path(path).read_text(encoding="utf-8"))["private_key"]
    except Exception:  # noqa: BLE001 - never echo the file content
        return None


def _pay_allowed() -> bool:
    return os.environ.get("SAFETOCALL_PAY", "").strip() == "1"


def _max_atomic() -> int:
    raw = os.environ.get("SAFETOCALL_MAX_PRICE_USDC", "0.10")
    try:
        return int(Decimal(raw) * 1_000_000)
    except (InvalidOperation, ValueError):
        return 100_000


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
        return json.loads(base64.b64decode(req))
    except Exception:  # noqa: BLE001
        return None


async def _check(chain_id: int, address: str) -> dict:
    try:
        chain_id = int(chain_id)
    except (TypeError, ValueError):
        return {"error": "chain_id must be an integer"}
    if chain_id not in SUPPORTED_CHAIN_IDS:
        return {"error": f"unsupported chain_id {chain_id}; supported: {list(SUPPORTED_CHAIN_IDS)}"}
    if not ADDR.match(address or ""):
        return {"error": "address must be 0x followed by 40 hex characters"}
    path = f"/v1/contract/{chain_id}/{address}"
    key = _key()
    headers = {"user-agent": "safetocall-mcp/0.1.0"}
    try:
        async with httpx.AsyncClient(base_url=_api(), timeout=TIMEOUT_SECONDS) as c:
            if key:
                headers[FREE_TIER_HEADER] = sign_free_tier(key)
            r = await c.get(path, headers=headers)
    except httpx.TimeoutException:
        return {"error": "timeout: no verdict (a brand-new contract can take up to ~25 s); try again"}
    except httpx.HTTPError as e:
        return {"error": f"network error: {type(e).__name__}"}
    if r.status_code == 200:
        return r.json()
    if r.status_code != 402:
        return {"error": f"HTTP {r.status_code}", "detail": r.text[:500]}
    if not (key and _pay_allowed()):
        return {
            "error": "payment required (x402)",
            "payment_required": _decode_402(r),
            "note": "no payment was made. Set SAFETOCALL_PAYER_KEY_FILE and SAFETOCALL_PAY=1 to pay per call, "
            "or use the free remote MCP at https://safetocall.xyz/mcp",
        }
    return await _paid(path, key, headers)


async def _paid(path: str, key: str, headers: dict) -> dict:
    try:
        from eth_account import Account
        from x402 import x402Client
        from x402.http.clients.httpx import x402_httpx_transport
        from x402.mechanisms.evm import EthAccountSigner
        from x402.mechanisms.evm.exact import ExactEvmScheme
        from x402.schemas.hooks import AbortResult
    except ImportError:
        return {"error": "payment needs the 'pay' extra: pip install 'safetocall-mcp[pay]'"}

    max_atomic, networks = _max_atomic(), _networks()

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
            base_url=_api(), timeout=TIMEOUT_SECONDS, transport=x402_httpx_transport(xc)
        ) as c:
            r = await c.get(path, headers=headers)
    except httpx.TimeoutException:
        return {"error": "timeout: no verdict; a 503 or timeout is not charged by the service"}
    except Exception as e:  # noqa: BLE001 - payment aborted by the guard or failed
        return {"error": f"payment not made: {e}"[:500]}
    if r.status_code == 200:
        return r.json()
    return {"error": f"HTTP {r.status_code}", "detail": r.text[:500]}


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
