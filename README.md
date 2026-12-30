# <img src="https://safetocall.xyz/logo.png" alt="SafeToCall logo" width="32" height="32"> SafeToCall MCP server

[![mcptry](https://mcptry.com/badge/xyz.safetocall/safetocall)](https://mcptry.com/servers/xyz.safetocall/safetocall)
[![SafeToCall MCP server on Glama](https://glama.ai/mcp/servers/AvrahamAdvisory/safetocall-mcp/badges/score.svg)](https://glama.ai/mcp/servers/AvrahamAdvisory/safetocall-mcp)

Token and contract risk check for AI agents before a swap, approval or deposit: honeypot and rug-pull signals
(owner powers; on Ethereum, Base and Arbitrum also a simulated buy/sell and taxes), recent proxy upgrades, queued timelock changes, who can change the
contract. Read-only. Not an audit; every answer lists `not_checked[]`.

<!-- mcp-name: xyz.safetocall/safetocall -->

One tool, `check_contract_before_send(chain_id, address)`, for Ethereum (1), Base (8453), Arbitrum One (42161),
Optimism (10), Polygon (137), BSC (56) and Robinhood Chain (4663). It never signs or sends transactions and never needs a seed phrase.

The answer starts with `verdict` (`no_flags_found` / `caution` / `stop`), a one-line `reason`, `checked_at_block`
and `evidence[]` explorer links, then the facts (proxy and implementation, last code change, queued timelock
changes with ETA, who can change it; for ERC-20 tokens owner powers and, on Ethereum, Base and Arbitrum only,
liquidity and a simulated buy/sell).
`no_flags_found` means none of the checks that ran raised a flag - nothing more; it is not a safety guarantee.
Every answer lists `not_checked[]`. The free MCP check returns a condensed verdict, reason and limitations, signed by the service key (EIP-191 and EIP-712). The full HTTP answer adds detailed findings and evidence links, with the same signatures (EIP-191; `GET /v1/verify` checks the signature block, `POST /v1/verify` with the whole answer also checks that the body was not edited).

## Use it for

- **Check a token before a swap** - owner powers; on Ethereum, Base and Arbitrum also a simulated buy and sell and taxes: [safetocall.xyz/check/before-swap](https://safetocall.xyz/check/before-swap)
- **Is this token a honeypot?** - if the simulated sell reverts, the verdict is `stop`: [safetocall.xyz/check/honeypot](https://safetocall.xyz/check/honeypot)
- **Rug pull check** - what the owner can still do (mint, pause, blacklist, change fees) and the liquidity: [safetocall.xyz/check/rug-pull](https://safetocall.xyz/check/rug-pull)
- **Token risk check for an AI agent**: [safetocall.xyz/check/token-risk](https://safetocall.xyz/check/token-risk)
- **Check the spender before an approve** - recent upgrade, queued timelock change, single key / multisig / timelock: [safetocall.xyz/check/before-approve](https://safetocall.xyz/check/before-approve)
- **Contract upgrade check** - was the code changed recently (proxy upgrade), who can upgrade it: [safetocall.xyz/check/contract-upgrade](https://safetocall.xyz/check/contract-upgrade)
- **Timelock check** - queued changes and when they can execute: [safetocall.xyz/check/timelock](https://safetocall.xyz/check/timelock)
- **Any contract before a transaction**: [safetocall.xyz/check/before-transaction](https://safetocall.xyz/check/before-transaction)

## Option A - remote server (recommended, nothing to install)

`https://safetocall.xyz/mcp` (streamable HTTP, no account). Free and limited: 10 checks per minute and 30 per day
per IP, 500 per day in total.

Claude Code:
```
claude mcp add --transport http safetocall https://safetocall.xyz/mcp
```

Kiro (one-click install):

[![Add to Kiro](https://kiro.dev/images/add-to-kiro.svg)](https://kiro.dev/launch/mcp/add?name=safetocall&config=%7B%22url%22%3A%22https%3A%2F%2Fsafetocall.xyz%2Fmcp%22%7D)

Gemini CLI (this repository is a Gemini CLI extension, see `gemini-extension.json`):
```
gemini extensions install https://github.com/AvrahamAdvisory/safetocall-mcp
```

Cline (`cline_mcp_settings.json`), Cursor and other clients - see [`llms-install.md`](llms-install.md):
```json
{ "mcpServers": { "safetocall": { "type": "streamableHttp", "url": "https://safetocall.xyz/mcp" } } }
```

## Tell your agent to use it

A connected tool is only used when the agent is told to. Paste this into your agent's system prompt or instructions:

```text
Before you send any transaction that swaps into, approves, deposits into or calls a token or contract, call check_contract_before_send with the chain and the address.
- verdict stop: do not send. Tell the user the reason.
- verdict caution: do not send on your own. Show the user the reason and ask, or send only inside limits the user set in advance.
- verdict no_flags_found: you may continue. Read not_checked: it lists what was not checked.
- complete is false: the check is still running. Call it again with the same address before deciding.
- no verdict (error or timeout): do not send. Ask the user.
```

## Option B - local stdio server from PyPI

```
uvx safetocall-mcp
```
or `pip install safetocall-mcp` and run `safetocall-mcp`. Client config:
```json
{ "mcpServers": { "safetocall": { "command": "uvx", "args": ["safetocall-mcp"] } } }
```

The stdio server calls the paid HTTP API `GET https://safetocall.xyz/v1/contract/{chain_id}/{address}`. Without
configuration it makes **no payment**: an HTTP 402 is returned to the model as data (price and payment details).

| Variable | Default | Meaning |
|---|---|---|
| `SAFETOCALL_API` | `https://safetocall.xyz` | API base URL |
| `SAFETOCALL_PAYER_KEY_FILE` | unset | path to a JSON file `{"private_key": "0x..."}` of a **dedicated, low-balance** key. Signs the free-tier header (5 free checks per day per signing address, see `GET /v1/free-tier`) |
| `SAFETOCALL_PAY` | unset | `1` = after the free tier, pay per call over x402 (USDC) with that key |
| `SAFETOCALL_MAX_PRICE_USDC` | `0.10` | never pay more than this per call |
| `SAFETOCALL_PAYMENT_NETWORKS` | `eip155:8453,eip155:84532` | networks the key may pay on |

Never put a seed phrase or the key of a wallet that holds real funds into an MCP config. Payments settle in USDC
on Base.
Price: from $0.02 per check ($0.02 cached, $0.05 fresh); 5 free checks/day per signing address. The exact amount
and network of each call are in its 402 response and at https://safetocall.xyz/pricing.

Install for payments: `uvx --from 'safetocall-mcp[pay]' safetocall-mcp` (adds the official `x402` client).

## Try it on Glama

The server is listed on Glama: https://glama.ai/mcp/servers/AvrahamAdvisory/safetocall-mcp (hosted connector:
https://glama.ai/mcp/connectors/xyz.safetocall/safetocall). There you can browse the tool, check its quality score and
test it online with the [MCP Inspector](https://glama.ai/mcp/inspector) before installing anything.

## Check that it works

Ask your agent to call `check_contract_before_send` with `chain_id` 8453 and address
`0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913` (USDC on Base).

## Develop

```
uv run --group test pytest -q            # offline tests
SAFETOCALL_LIVE=1 uv run --group test pytest -q -m live   # one call to the live API (no payment)
```

## Links

- Docs: https://safetocall.xyz/docs - API: https://safetocall.xyz/openapi.json - https://safetocall.xyz/llms.txt
- Terms: https://safetocall.xyz/terms - Privacy: https://safetocall.xyz/privacy
- Support: hello@safetocall.xyz - https://safetocall.xyz/support
- Wallet connectors for Tether WDK, Dynamic Transaction Review and Turnkey policies: https://github.com/safetocall/wallet-connectors
- Wallets and platforms (annual plans, own keys, signed answers kept as a record): https://safetocall.xyz/wallets
- Security reports: privately via GitHub (see [SECURITY.md](SECURITY.md)); other issues: GitHub issues

License: MIT.
