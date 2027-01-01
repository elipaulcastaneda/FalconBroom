# Frontend environment file (`.env`)

This file contains local environment variables used by the frontend during development. It is intentionally not tracked by git.

Quick steps:

- Copy `frontend/.env.example` to `frontend/.env` (or edit `frontend/.env` directly).
- Set `VITE_SUPABASE_URL` and `VITE_SUPABASE_ANON_KEY` to the Supabase project
  URL and publishable/anon key.
- Set `VITE_API_URL` to the API origin. Vite development defaults to
  `http://127.0.0.1:3009` when it is unset; a production browser build must use
  the API's HTTPS origin.
- Restart the Vite dev server / Tauri dev process so the variables are picked up.

Security recommendations:

- Do not commit `frontend/.env` to source control.
- Restrict file permissions locally (on Unix/macOS): `chmod 600 frontend/.env`.
- Vite embeds `VITE_*` values in browser JavaScript; they are public configuration,
  not secrets. The Supabase publishable/anon key is intended for client use and
  must be protected by correct Supabase policies. Never put a Supabase
  service-role key, `DATA_ENC_KEY`, or another server secret in a frontend
  environment file.
- Configure production values in the Vercel project settings. Do not commit
  production values to `.env` files or include them in screenshots or logs.
- `VITE_FALCONBROOM_TEST_ACCOUNT_DELETION` is a specialized opt-in test-build
  gate; keep it unset for ordinary development and production builds. See
  [`supabase/README.md`](../supabase/README.md).
