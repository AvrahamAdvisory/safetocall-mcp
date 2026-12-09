# Installing the SafeToCall MCP server in Cline

SafeToCall is a read-only check of an EVM contract before you send a transaction: recent upgrade, queued timelock
change, who can change it. Not an audit; every answer lists `not_checked[]`. One tool: `check_contract_before_send`
(`chain_id`, `address`). It never signs or sends transactions and never needs a private key or seed phrase.

## Option A - remote server (no local install)
Add this entry to `cline_mcp_settings.json` under `mcpServers` (`type` must be `streamableHttp`; without it Cline
uses legacy SSE):

```json
{
  "mcpServers": {
    "safetocall": {
      "type": "streamableHttp",
      "url": "https://safetocall.xyz/mcp",
      "disabled": false,
      "autoApprove": []
    }
  }
}
```

Free, no account: 10 checks per minute and 30 per day per IP, 500 per day in total.

## Option B - local stdio server from PyPI
Requires `uv` (provides `uvx`). Add:

```json
{
  "mcpServers": {
    "safetocall": {
      "command": "uvx",
      "args": ["safetocall-mcp"],
      "env": { "SAFETOCALL_API": "https://safetocall.xyz" },
      "disabled": false,
      "autoApprove": []
    }
  }
}
```

The stdio server calls the paid HTTP API. Without further configuration it makes no payment: the tool returns the
HTTP 402 payment requirements as data. Optional free tier and x402 payment (opt-in, price-capped) are described in
the README (`SAFETOCALL_PAYER_KEY_FILE`, `SAFETOCALL_PAY`, `SAFETOCALL_MAX_PRICE_USDC`). Never put a seed phrase or
the key of a wallet that holds real funds into this config.

## Check that it works
Ask Cline to call `check_contract_before_send` with `chain_id` 8453 and address
`0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913` (USDC on Base). The answer starts with `verdict`
(`no_flags_found` / `caution` / `stop`), `reason`, `checked_at_block` and `evidence[]`.
`no_flags_found` means none of the checks that ran raised a flag, nothing more; `not_checked[]` lists what was not
checked.
