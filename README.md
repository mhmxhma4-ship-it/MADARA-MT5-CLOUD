# MADARA MT5 CLOUD

API and account control plane for the external MADARA GOLD bot.

## Current capabilities

- Public health and infrastructure diagnostics: `GET /health`, `GET /diagnostics`.
- Admin console: `/management` (authenticate with the existing master API key).
- Create and revoke per-bot API keys: `POST /v1/keys`, `GET /v1/keys`, `POST /v1/keys/{id}/revoke`.
- Create, list and delete account metadata: `/v1/accounts`.
- Per-key account ownership: each bot API key sees only account records created under that key.
- API keys are stored as SHA-256 hashes; plaintext is returned once at creation.

## Authentication

Send `Authorization: Bearer YOUR_API_KEY` for all `/v1/*` endpoints. The existing `MADARA_API_KEY` environment variable remains the master administrator key. Never commit it to GitHub or expose it in bot source code.

## Important current limitations

This milestone manages API keys and account metadata only. It does not yet connect to MT5, store broker passwords, or create terminal processes. `POST /v1/terminals` remains unavailable until an MT5 runtime is installed and validated.

Do not submit real or demo broker passwords yet. A secure encrypted credential store, isolated terminal runtime, process supervision and broker demo login test are still required.

Railway free usage does not guarantee an always-on MT5 terminal or 24/7 execution. No paid service should be added without explicit approval.
