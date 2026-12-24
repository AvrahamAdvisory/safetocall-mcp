# Changelog

## 0.2.0

- Each answer has a new field `signature_check`: `usable` is true when the answer is signed by SafeToCall, unchanged, for the
  address and chain that were asked, and at most 10 minutes old. `valid` speaks about the signature alone. `age_seconds` and
  a one-line `note` say the rest. The check runs on your machine; it makes no request.
- A `stop` is shown whatever the status of the response, also when it is only in the signed text, in a list, inside another
  text or inside an error message. Before, a `stop` in an error response was shown as an error.
- One response holds one answer. A list, or an answer inside another text or inside an error message, is an error without a
  verdict, and so is one with a `caution` under a field name that is there twice. When a part of the response says `caution`
  and there is no usable verdict, the result has `says: "caution"` and `says_note`.
- An answer of a check that had not finished (`complete` present and not true, or `pending`) has `partial: true` and a
  note. It is never shown as `no_flags_found`.
- Any other verdict value than `no_flags_found`, `caution` and `stop` (for example the word `safe`), an answer without a
  `not_checked` list of texts, and `no_flags_found` for a token whose checks did not all pass are shown as `verdict: null`, with
  `verdict_as_returned` and the reason in `malformed`. A `stop` stays a `stop`.
- `SAFETOCALL_MAX_PRICE_USDC` with a value that is not a number (for example `0,05`): nothing is paid, and the result says
  so. Before, the limit was then 0.10.
- The time limit covers the whole answer (a paid call keeps its limit per read). Redirects are not followed.
- An answer that cannot be read, or is nested very deep, is an error without a verdict.
- New dependency: `safetocall` (our own package, no further dependencies).

This server shows an answer. It does not hold or send transactions.

## 0.1.2

Published 2026-12-14.
