# MADARA MT5 CLOUD

Cloud-hosted MT5 terminal feasibility test.

## Current milestone

This first deployment is an infrastructure diagnostic only. It does **not** yet create or log in to an MT5 terminal.

It checks whether a Railway Linux container can stay online with the required Linux/X11/Wine runtime prerequisites installed. Only after this passes will we add the official MT5 installer and test one demo account.

## Endpoints

- `GET /health` — service health
- `GET /diagnostics` — runtime, memory and Wine/Xvfb availability

## Deploy

Deploy this repository to Railway using the included Dockerfile.

Do not add broker passwords, MT5 logins, API keys, or Supabase secrets until the secure credential flow is implemented.

## Important constraints

- Railway is still cloud compute; this avoids managing a personal Windows VPS, not the need for compute.
- Railway Free resource limits may be insufficient for Wine + MT5. A successful health check does not prove MT5 can run reliably.
- First target: one demo terminal, then a 24-hour stability test.
