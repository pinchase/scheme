# Tawi — Membership, activities and wallet platform

Tawi is a Django REST + React application foundation for a deposit-based membership platform. It uses PostgreSQL in production, a double-entry immutable financial ledger, isolated per-deposit maturity, referral fee allocation, and reserved funds for administrator-reviewed withdrawals.

## Stack

- Django / Django REST Framework, PostgreSQL, JWT authentication
- React, Vite, Tailwind CSS, Recharts, Lucide icons
- Safaricom Daraja STK Push and callback architecture; credentials are supplied through environment variables
- Email backend configurable; console backend for local development

## Development

1. Install Python 3.11+ and Node 20+.
2. Create a virtual environment and install `requirements.txt`.
3. Copy `.env.example` to `.env`; set a long random `DJANGO_SECRET_KEY`. For PostgreSQL, set `DATABASE_URL`.
4. Run `python manage.py migrate` and `python manage.py createsuperuser`. There is no public admin registration; Django's createsuperuser command provisions the single administrator.
5. Run the API with `python manage.py runserver` and the UI with `npm install && npm run dev`.
6. Create a frontend `.env` with `VITE_API_URL=http://127.0.0.1:8000/api`.

The UI uses clearly labeled zero balances until authenticated API data is available. Never treat demo values as funds.

## Run with Docker Compose

Docker Compose starts PostgreSQL, the Django API, and an Nginx-served React build. The database is private to the Compose network and persists in the `postgres_data` volume.

1. Install Docker Engine/Desktop with the Compose plugin.
2. Copy `.env.example` to `.env`. Replace `DJANGO_SECRET_KEY` and `POSTGRES_PASSWORD` with long random values before starting. Keep `.env` out of version control.
3. Start the stack with `docker compose up --build -d`.
4. Create the one administrator with `docker compose exec api python manage.py createsuperuser`.
5. Open `http://localhost:8080`. Check `docker compose ps` and `docker compose logs api` if a service is unhealthy.
6. Stop the services with `docker compose down`; this keeps the database volume.

The Compose entrypoint applies migrations before starting the single API container. For multiple API replicas, run migrations once as a release job and start containers with `SKIP_MIGRATIONS=1`. The frontend proxies `/api/`, `/django-admin/`, and `/static/` to Django. The API and database are not published on host ports.

Compose defaults to `DEBUG=1` for local use. For deployment, set `DEBUG=0`, a real `ALLOWED_HOSTS`, HTTPS `FRONTEND_ORIGIN`, and put the web service behind a TLS reverse proxy that forwards `X-Forwarded-Proto`. Configure backups for the Postgres volume and a publicly reachable Daraja callback URL. Do not expose the development Compose setup directly to the internet.

## Environment

See `.env.example`. Never commit `.env`. Daraja requires sandbox consumer key/secret, shortcode, passkey and callback URL. A callback URL must be publicly reachable by Safaricom. The integration remains unavailable until configured. Use sandbox credentials and a sandbox shortcode for development. No live payment or payout should be enabled until provider permissions, business and compliance approvals are complete.

## Database and administration

PostgreSQL is recommended for production. SQLite is supported locally for development. Apply schema changes with `python manage.py makemigrations && python manage.py migrate`. Provision the one master administrator through a trusted deployment command (`createsuperuser`) or the platform's secure provisioning process, never through the public API. Django admin/API administrative access is restricted to staff users.

## Main routes

- `/` is the public landing page; `/login` and `/register` are separate authentication pages; `/dashboard` is the authenticated application.
- Unauthenticated visits to `/dashboard` are redirected to `/login`. Successful sign-in opens `/dashboard`; signing out returns to `/`.
- `POST /api/auth/register/`, `POST /api/auth/token/`, `POST /api/auth/token/refresh/`
- `GET/PATCH /api/profile/`, `GET /api/wallet/`, `GET /api/transactions/`
- `POST /api/deposits/`, `POST /api/withdrawals/`
- `GET /api/activities/`, `POST /api/activities/{id}/submit/`
- `POST /api/daraja/callback/` (public provider callback; payloads are persisted and deduplicated)
- `GET /api/admin/overview/`, `GET /api/admin/withdrawals/`, `POST /api/admin/withdrawals/{id}/decision/`

## Financial rules

Amounts are stored as integer KSh minor units. Confirmed deposits post balanced journal lines atomically: debit payment clearing for the gross, credit restricted user liability for 88%, and credit fee revenue for 12%. When referred, 2% of gross is reclassified from fee revenue to referral payable. Every restricted deposit matures at its own server-generated `confirmed_at + 72 hours`. Withdrawal requests atomically reserve eligible funds and admin decisions either consume or release the reservation. Activity awards require an approved submission and a funded budget.

## Testing and deployment

Run `python manage.py test`. Set `DEBUG=0`, strong secret, allowed hosts, HTTPS cookie settings, PostgreSQL, SMTP/Resend-compatible email provider, and a real callback URL for deployment. Host Django on an appropriate Python host (for example Render/Fly.io/AWS) and the Vite static frontend on Vercel. Configure CORS/CSRF origins, database backups, error monitoring, and webhook monitoring before production. Payouts require separate Daraja B2C configuration and explicit approval; this project does not mark a payout complete without a provider confirmation.

This repository is an implementation foundation, not a claim of regulatory approval or live payment readiness. Review legal, tax, consumer-protection, payment-provider and data-protection requirements before launch.

## Deploy the frontend to Vercel with the API on Render

This repository can host the Vite frontend on Vercel while Django remains on Render. The included `vercel.json` sends browser routes such as `/login`, `/register`, and `/dashboard` back to the SPA entry point.

1. Push this repository to GitHub, then create a Vercel project importing that repository.
2. Set the Vercel project root to the repository root. Use the Vite framework preset, build command `npm run build`, and output directory `dist` (install command `npm ci`).
3. Add the Vercel environment variable `VITE_API_URL` with the deployed API base URL, for example `https://scheme-dz8n.onrender.com/api`. This is a public API URL, not a secret. Vite embeds `VITE_` variables into the frontend at build time, so redeploy after changing it.
4. After Vercel gives the project its production domain (for example `https://your-project.vercel.app`), add `FRONTEND_ORIGIN=https://your-project.vercel.app` to the Render web service environment. Keep the origin exact, without a trailing slash, and save/redeploy the Render service. If using multiple approved frontend domains, set `FRONTEND_ORIGINS` to a comma-separated list instead.
5. In Render, make sure `DJANGO_SECRET_KEY`, `DEBUG=0`, `ALLOWED_HOSTS=scheme-dz8n.onrender.com`, and `DATABASE_URL` are set for this codebase. `DATABASE_URL` should be Render's internal PostgreSQL URL when the database and web service are in the same Render region. For automatic migrations on Free, use the Docker runtime and the repository's `Dockerfile` (see below). If the existing service is native Python, use the Start Command workaround instead.
6. Verify `https://scheme-dz8n.onrender.com/api/health/` reports `{"status":"ok","database":"ok"}`, then open the Vercel domain and check registration/login in the browser. The Render free web service may take time to wake after idle.

Do not put `DJANGO_SECRET_KEY`, Daraja credentials, database credentials, or email credentials in Vercel. Only `VITE_API_URL` belongs in the frontend environment.

### Apply migrations on Render's free web-service plan

The local `migrate` command only updates the local development database. On Render Free, dashboard Shell and the pre-deploy hook aren't available. The easiest setup for a Docker-runtime service is:

1. Confirm the Render web service uses **Docker** as its runtime and builds this repository's root `Dockerfile`. The Docker image entrypoint runs `python manage.py migrate --noinput` before Gunicorn and binds Gunicorn to Render's assigned `$PORT`.
2. Set `DATABASE_URL` to the Render PostgreSQL database's **Internal Database URL**, and set `DEBUG=0`, `DJANGO_SECRET_KEY`, and `ALLOWED_HOSTS` in the service environment.
3. Deploy the latest commit and check the deploy logs for `Applying core.0001_initial... OK`. Then check `/api/health/` for `{"status":"ok","database":"ok"}`.

Adding a Dockerfile does not change the runtime of an already-created native Python service. Render documents runtime changes through its API or a Blueprint; otherwise create a Docker web service from this repo and copy over the environment variables. If the service remains native Python, use this **Start Command** workaround:

```sh
python manage.py migrate --noinput && gunicorn config.wsgi:application --bind 0.0.0.0:$PORT --workers 1 --timeout 60
```

Set the environment variables above, save this Start Command, and deploy. Both approaches run migrations at startup, so startup takes longer. Paid Render web services can use the dedicated **Pre-Deploy Command** set to `python manage.py migrate --noinput` instead. [Render Shell availability](https://render.com/docs/ssh), [Render deploy commands](https://render.com/docs/deploys), [changing an existing service runtime](https://render.com/changelog/change-an-existing-services-runtime-via-api-or-blueprint)

If there is no Render Postgres database, create one and set its URL before deploying. Render's free Postgres databases expire after 30 days, so that plan is suitable for testing and demos, not for retaining real member balances or financial records. [Render free-tier limitations](https://render.com/docs/free)
