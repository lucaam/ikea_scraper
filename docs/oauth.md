# OAuth2 / OpenID Connect login

The GUI can authenticate administrators with an OAuth2 / OpenID Connect
provider (Authentik, Keycloak, Google, Microsoft Entra ID, GitHub, ...)
instead of, or in addition to, `ADMIN_TOKEN`.

## Settings

| Variable | Description |
|---|---|
| `OAUTH_CLIENT_ID` | Client id registered at the provider. |
| `OAUTH_CLIENT_SECRET` | Client secret (a secret: Kubernetes Secret or `.env`, never in plain values). |
| `OAUTH_SERVER_METADATA_URL` | OpenID discovery URL (`https://<idp>/.well-known/openid-configuration`). Recommended: endpoints and keys (JWKS) come from there. |
| `OAUTH_AUTHORIZE_URL`, `OAUTH_TOKEN_URL`, `OAUTH_USERINFO_URL` | Explicit endpoints, for providers without discovery (GitHub). |
| `OAUTH_JWKS_URI`, `OAUTH_ISSUER` | Keys and issuer that verify the ID token when the endpoints are explicit. |
| `OAUTH_SCOPE` | Scopes asked for (default `openid profile email`). |
| `OAUTH_REDIRECT_URI` | Public callback URL, e.g. `https://ikea.example.com/auth`. Always set it behind a reverse proxy (see below). |
| `OAUTH_ADMIN_GROUPS` | Provider groups (comma separated) whose members are administrators. Other users are administrators only if an administrator gives their e-mail the `admin` role in the GUI (*Accessi*). |
| `OAUTH_ASSUME_EMAIL_VERIFIED` | The roles given in the GUI apply only to e-mails with `email_verified=true`. With providers that send no such claim but only return verified e-mails (GitHub) set `true`. Never with Microsoft Entra ID, whose `email` claim is not verified: use groups. |
| `OAUTH_TIMEOUT_SECONDS` | Timeout of the calls to the provider (default 10 s). |
| `SECRET_KEY` | Session cookie key, at least 32 random characters. |
| `SESSION_COOKIE_SECURE` | `auto` (default): `Secure` when the request arrives over HTTPS through the trusted proxy; `true` forces it. |
| `SESSION_MAX_AGE_SECONDS`, `SESSION_IDLE_TIMEOUT_SECONDS` | Lifetime of a GUI session (default 12 hours) and expiry after a period without activity (default 2 hours, `0` = never). They apply to OAuth sessions too: then the GUI asks for a new login, which the provider may grant without a password while its own session is open. |

The login uses PKCE (S256) on top of the client secret, and the ID token is
verified (signature, issuer, audience, nonce). The GUI keeps its sessions on
the server: logging out, or revoking a session in *Accessi*, ends it for good.
Logging out of the GUI does not log out of the provider.

## Registering the client

1. At the provider create an OAuth2/OIDC application of type "web"
   (confidential client).
2. Redirect/callback URL: `https://<gui-host>/auth` (locally
   `http://127.0.0.1:8081/auth`). It must equal `OAUTH_REDIRECT_URI`.
3. Copy the client id and secret.
4. For group-based administrators, have the provider include the groups
   claim (`groups`, `memberOf` or `member_of`) and set `OAUTH_ADMIN_GROUPS`.

## Authentik

Applications → Providers → *OAuth2/OpenID Provider*: client type
*Confidential*, redirect URI `https://ikea.example.com/auth` (strict), scopes
`openid`, `email`, `profile` (Authentik adds the `groups` claim to
`profile`). Create the application with slug `ikea-scraper`, then:

```bash
OAUTH_CLIENT_ID=<client-id>
OAUTH_CLIENT_SECRET=<client-secret>
OAUTH_SERVER_METADATA_URL=https://auth.example.com/application/o/ikea-scraper/.well-known/openid-configuration
OAUTH_REDIRECT_URI=https://ikea.example.com/auth
OAUTH_ADMIN_GROUPS=authentik Admins
SESSION_COOKIE_SECURE=true
```

Bind the application to the groups allowed to log in (Authentik refuses the
others before they reach the GUI).

## Keycloak

Clients → *Create client*: OpenID Connect, client authentication on, valid
redirect URI `https://ikea.example.com/auth`. Add a *Group Membership* mapper
(token claim name `groups`, full group path off) to the client's dedicated
scope.

```bash
OAUTH_SERVER_METADATA_URL=https://keycloak.example.com/realms/home/.well-known/openid-configuration
OAUTH_ADMIN_GROUPS=ikea-admins
```

## Google

Google Cloud console → APIs & Services → Credentials → *OAuth client ID*
(web application), authorised redirect URI `https://ikea.example.com/auth`.
Google sends no groups: give the administrators' e-mails the `admin` role in
*Accessi* (log in once with `ADMIN_TOKEN` to do it).

```bash
OAUTH_SERVER_METADATA_URL=https://accounts.google.com/.well-known/openid-configuration
```

## GitHub (OAuth2 only)

GitHub → Settings → Developer settings → OAuth Apps → *New OAuth App*,
callback `https://ikea.example.com/auth`.

```bash
OAUTH_CLIENT_ID=<client-id>
OAUTH_CLIENT_SECRET=<client-secret>
OAUTH_AUTHORIZE_URL=https://github.com/login/oauth/authorize
OAUTH_TOKEN_URL=https://github.com/login/oauth/access_token
OAUTH_USERINFO_URL=https://api.github.com/user
OAUTH_SCOPE=read:user user:email
OAUTH_REDIRECT_URI=https://ikea.example.com/auth
# GitHub sends no email_verified, but the public e-mail can only be a verified one
OAUTH_ASSUME_EMAIL_VERIFIED=true
```

GitHub has no OIDC groups: register the administrators in *Accessi*.

## With Helm

Put the values in the GUI Secret, created by the chart from `gui.secrets.*`
or existing (`gui.existingSecret`, recommended with GitOps):

```yaml
gui:
  secrets:
    oauthClientId: <client-id>
    oauthClientSecret: <client-secret>   # better: --set-string or an existing Secret
    oauthServerMetadataUrl: https://auth.example.com/application/o/ikea-scraper/.well-known/openid-configuration
    oauthRedirectUri: https://ikea.example.com/auth
    oauthAdminGroups: authentik Admins
  env:
    SESSION_COOKIE_SECURE: true
```

With OAuth configured the chart generates no `ADMIN_TOKEN`; set
`gui.secrets.adminToken` (or the key in the existing Secret) to keep the
token login for scripts and emergencies.

## Behind a reverse proxy

The proxy terminates TLS and forwards plain HTTP to the GUI. For the GUI to
know the public scheme and host:

- set `OAUTH_REDIRECT_URI` to the public URL;
- trust the proxy's `X-Forwarded-*` headers: uvicorn's
  `--forwarded-allow-ips` (the chart passes `gui.forwardedAllowIps`; with
  Compose set `FORWARDED_ALLOW_IPS` in `.env`, see
  [Deploy](deploy.md#docker-compose));
- keep `SESSION_COOKIE_SECURE=auto` (the cookie becomes `Secure` once uvicorn
  trusts the proxy) or force `true`.

Without `OAUTH_REDIRECT_URI` the GUI derives the callback from the request
headers (`X-Forwarded-Proto`, `X-Forwarded-Host`, `X-Forwarded-Prefix` or
`Forwarded`), which depend on the proxy and can be written by a client: the
provider refuses an address it does not know, but with a fixed value the
login does not depend on the headers. *Sistema* shows a warning in that case.
Without these settings the provider gets an `http://...` redirect URI and
refuses the login with "redirect_uri mismatch".

`/login` and `/auth` accept at most 30 requests a minute per client address
(see [Security of the GUI](deploy.md#security-of-the-gui)).
