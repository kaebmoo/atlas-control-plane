# ADR 0005 — Sign in through an organisational OIDC provider

- **Status:** Proposed
- **Date:** 2026-11-30
- **Deciders:** Atlas owner and the organisation's identity and security owners.
  G3 waits for acceptance and the IdP facts below.

## Owner note (2026-12-01)

Atlas will keep its local users, sessions and API tokens. The owner has deferred
connecting to an organisational identity provider, and G3 remains parked.
G1 and G4 have no dependency on ADR 0005.

## Context and forces

[GM-21](../specs/guarantee-matrix.md) records that Atlas accepts local passwords
and Atlas tokens today. Users need to sign in through their organisation's
identity provider (IdP) while Atlas continues to own users, roles and
sessions. Atlas core uses the Python standard library. Flow Designer is its
browser transport. [ADR 0001](0001-multi-tenancy-silo-vs-pooled.md) makes one
IdP configuration per Atlas instance sufficient.

## Decision

### 1. Option A — Atlas completes the authorization-code flow

Configure one confidential OIDC client per instance. The browser follows an
authorization redirect through Flow Designer, which receives the callback and
forwards it server-to-server. Atlas makes the code exchange, validates the IdP
response, finds the Atlas user and issues the ordinary Atlas session.

[OIDC Core §3.1.3.7](https://openid.net/specs/openid-connect-core-1_0.html#IDTokenValidation)
permits TLS server validation in place of checking the ID-token signature
when the client receives the ID token directly from the token endpoint.
Use that option only on this direct response. Atlas accepts no ID token from
the browser, Flow Designer, an arbitrary header, or any other downstream
caller. Whenever OIDC is configured, require HTTPS for the issuer,
authorization endpoint, token endpoint and registered browser redirect URI,
including in test deployments. Reject non-HTTPS configuration at startup.
Read the endpoint URLs from operator configuration and reject token endpoint
redirects. Use certificate chain and hostname validation for the exchange.
The token endpoint client uses the deployment's default CA store unless
`ATLAS_OIDC_CA_FILE` points to a PEM CA bundle. When provided, load only
that bundle for the exchange. An unreadable or invalid bundle fails startup
(question 1).

The standard library provides HTTP over validated TLS through
`urllib.request` and `ssl`, constant-time comparisons through `hmac`,
hashing through `hashlib`, JSON and base64url handling through `json` and
`base64`, and randomness through `secrets`. It supplies no supported
application API for verifying RSA/ECDSA JWT signatures. TLS certificate
validation itself is separate from JWT verification. Do not implement JWT
cryptography in application code. If the organisation requires local JWT
signature verification, or the registered setup cannot use this direct,
TLS-validated exchange, Option A needs a new decision. Encrypted ID tokens
and IdP-specific extensions to validation or logout are **to be confirmed
against the specification text** for the required profile before any
extension is included.

### 2. Bind the code exchange to the browser and validate the response

1. Flow Designer starts the flow with a same-origin, CSRF-protected POST.
   Its server encodes 32 random bytes as an unpadded base64url `browser_binding`
   and keeps it in a short-lived, host-only `Secure`, `HttpOnly`, `SameSite=Lax` cookie
   scoped to `/auth/oidc/callback`. The server sends it to Atlas over a
   private TLS transport. Atlas independently generates 32-byte random
   `state`, `nonce`, and PKCE verifier values using unpadded base64url
   (43 characters each). Atlas holds pending attempts in process memory,
   keyed by the SHA-256 digest of state, with the browser-binding digest,
   nonce, verifier and creation/expiry times. Expire after five minutes,
   bound the store to 1,024 live attempts per instance and consume a matched
   attempt atomically before any exchange, including when processing a
   provider error. A mismatched browser binding never consumes the attempt.
   Compare the binding and consume a matching attempt under the same lock.
   Restart clears the attempts.
2. Atlas returns an authorization URL with `response_type=code`, configured
   `client_id` and exact `redirect_uri`, `scope=openid`, `state`, `nonce`,
   and the SHA-256 base64url PKCE challenge with
   `code_challenge_method=S256`. The redirect URI is the configured public
   Flow Designer callback, registered exactly with the IdP and reused
   verbatim at the token endpoint. The request URL, forwarded headers and
   callback parameters cannot choose it. No caller-supplied return URL.
   [OIDC Core authorization-code flow](https://openid.net/specs/openid-connect-core-1_0.html#CodeFlowAuth).
   [RFC 7636 PKCE](https://www.rfc-editor.org/rfc/rfc7636#section-4).
3. Flow Designer's server callback reads a single `state` and either one
   `code` or an IdP `error`, plus the bound cookie. It forwards those through
   one typed Atlas operation, clears the cookie and redirects to a fixed app
   landing page or sign-in page. A new start in the same browser replaces
   the previous binding cookie. Atlas rejects absent, wrong, expired or
   reused state and a mismatched browser binding. With a matched callback
   and code, Atlas sends `grant_type=authorization_code`, `code`, the exact
   `redirect_uri` and `code_verifier` to the pinned token endpoint using
   the registered `client_secret_basic` method. Bound request/response
   reads and timeouts. Do not retry a consumed code or log a raw IdP error.
4. Atlas parses a successful token response and requires a non-empty
   `id_token` and `access_token` and Bearer `token_type` (case-insensitive).
   Accept only the registered signed compact JWT profile, proposed
   `RS256`, with a non-empty signature segment and no encryption. Decode
   bounded JSON with unique claim keys. The transport substitution for
   signature verification leaves these mandatory Atlas checks:

   | Field | Proposed acceptance |
   | --- | --- |
   | `iss` | Exact string match to the configured issuer. |
   | `sub` | Non-empty, case-sensitive subject string, at most 255 ASCII characters. |
   | `aud` | The exact registered client ID, as a string or a singleton string array. Reject additional audiences in this profile. |
   | `azp` | If present, a string equal to the registered client ID. |
   | `exp` | Finite numeric timestamp, strictly later than Atlas's current time. |
   | `iat` | Finite numeric timestamp between attempt creation minus 60 seconds and Atlas's current time plus 60 seconds. |
   | `nonce` | Exact constant-time match to this attempt's nonce. |

   Reject booleans for both timestamp fields. This registration requests
   neither `acr` nor `max_age`. Atlas uses the
   ID token for sign-in only, makes no UserInfo call, and discards all IdP
   tokens after validation. Claim types, audience policy and timing margins
   above are the proposed Atlas profile. See
   [OIDC Core ID Token Validation](https://openid.net/specs/openid-connect-core-1_0.html#IDTokenValidation).

### 3. Use pre-provisioned Atlas identities and normal sessions

Link the exact `(issuer, subject)` pair to one stable user ID by an Atlas
operator action. The organisation's username claim can assist provisioning
or display, but is never an automatic account-linking key. Atlas account
status and role apply at issuance and on every authenticated API request.
An unmapped, disabled or deleted account cannot sign in. A username
rename preserves its binding. Deleting a user removes the link. Recheck
the live binding and active status when the session is issued, so a concurrent
unlink or disablement cannot issue a session on an outdated decision.
No IdP groups or roles grant Atlas permissions.

Reuse `Database.create_login_session` and its TTL, cap and token hashing.
The usual one-time Atlas session bearer is returned only to the Flow Designer
server through the private login channel. Flow Designer seals it in its
existing HTTP-only session cookie. No raw bearer travels in a browser URL
or JavaScript response. Store no raw Atlas bearer or IdP token in SQLite.
Audit `auth.oidc_login` under the mapped username with Atlas user ID
as the resource and `{token_id}` as details. Failures return fixed codes,
without claims, nonce, state, code, or token material.

Default logout revokes the Atlas session via `POST /api/auth/logout` and clears
the Flow Designer cookie. The IdP session can persist and sign the user in
again. IdP logout and IdP deprovisioning of already-issued Atlas sessions
need separate decisions. Keep at least one local password-admin account for
break-glass access and maintain Atlas-side disable/revoke for immediate access
removal. The existing local password and API-token flows remain operational.
An operator provisioning an IdP-only user can use a strong random local
password that is discarded after creation.

## Findings from the code

- `atlas/app.py::AtlasHandler._dispatch` handles local
  `POST /api/auth/login` before bearer RBAC. The login branch in
  `_handle_api` rate-limits local passwords by username and TCP peer,
  calls `atlas/db.py::Database.verify_user_password` for PBKDF2 and active
  status, then calls `create_login_session`. That helper issues a random
  bearer once, persists its hash with `purpose=session` and atomically
  enforces expiry cleanup and the active-session cap. It currently verifies
  the user exists, with active/password checks in the caller. OIDC needs
  its own atomic active-user and binding check at issue time and its own
  bounded pre-auth routes. Admin-issued API credentials come separately
  from `POST /api/tokens`, `atlas/admin.py::main` and
  `Database.create_api_token` (`purpose=api`). The local logout handler
  revokes the current Atlas token only.
- `atlas/db.py::Database.authenticate_api_token` joins the live user
  row on each request. This supports Atlas-managed roles and disablement
  without copying IdP claims into permissions. The users table has
  no durable issuer/subject link and a mutable username, so username
  lookup alone is inadequate. Account deletion and session revocation
  are existing DB operations.
- Flow Designer's `src/lib/atlas-api.server.ts::atlasLogin` consumes the
  Atlas session response on its server, and
  `src/lib/auth.server.ts::loginWithAtlas` seals the bearer in the
  existing cookie. Its repo contract keeps roles and auth in Atlas.
  That supports code forwarding and the same session transport, but a
  browser callback still needs an exact publicly registered redirect URI
  and a binding to the original browser. Reusing a user-supplied
  `Host` or return path would cross that boundary. Atlas itself has no
  built-in TLS server. The deployment needs a TLS ingress for Flow
  Designer and a private TLS path from its server to Atlas, as well as
  Atlas's verified outbound TLS to the IdP.
- `atlas/app.py::run_server` creates one `AtlasHttpServer` listener,
  and `AtlasHttpServer.__init__` uses the standard HTTP server without TLS.
  `AtlasHandler._dispatch` can bypass user bearer auth for a particular
  path, but cannot enforce which service can reach that path at ingress.
  The existing login branch in `_handle_api` gets its peer key from
  `client_address[0]`. On the proposed server-to-server path, that key
  represents Flow Designer or its proxy rather than the browser. Any
  client that could reach an unauthenticated start route could fill the
  bounded attempt store and interrupt sign-in. A per-peer limiter alone
  could throttle all proxied sign-ins together (question 8).
- `atlas/config.py::Config.from_env` has no OIDC settings today.
  `atlas/outbound.py::_PinnedHTTPSConnection.connect` already uses
  `ssl.create_default_context()` with a verified hostname for outbound
  webhooks. For OIDC, `ssl.create_default_context(cafile=...)` can load
  the dedicated bundle in place of default roots while keeping certificate
  and hostname verification. Apply that context only to the token exchange.
- `scripts/gate.sh` declares Python and Node prerequisites, and the
  repository has no HTTPS certificate fixture. The Python standard
  library can load a server certificate and key with
  `ssl.SSLContext.load_cert_chain` and validate a peer with a configured
  `SSLContext`. It has no supported certificate or key generation API.
  The OpenSSL CLI is an additional gate prerequisite under question 7's
  proposed default. [Python ssl documentation](https://docs.python.org/3.11/library/ssl.html#ssl.SSLContext.load_cert_chain).

## API and schema

These routes dispatch before Atlas user bearer authorization. Place them
behind private TLS ingress restricted to Flow Designer's server and require
its deployment-configured `X-Atlas-OIDC-Transport-Secret` header on both
routes (question 8). Require one header with the configured value, a
43-character unpadded base64url encoding of 32 random bytes. Compare
validated ASCII values with `hmac.compare_digest`. Authenticate the
transport before body reads, attempt allocation or lookup, or upstream
requests, even when the loopback bypass is enabled. Close the connection
on a pre-body rejection with an unread body. Keep the secret server-side
and out of logs, audit details, responses, and SQLite.
All responses use `Cache-Control: no-store`. Input bodies are closed JSON
objects. A binding or state uses exactly 43 unpadded base64url characters.
A code is a non-empty opaque string (up to 4,096 UTF-8 bytes). The request
body cap is 8 KiB.

| Route | Request | Success |
| --- | --- | --- |
| `POST /api/auth/oidc/start` | `{browser_binding: string}` | HTTP 200 `{authorization_url: string}` |
| `POST /api/auth/oidc/complete` | `{browser_binding: string, state: string, code: string}` or `{browser_binding: string, state: string, provider_error: true}` | HTTP 200 `{token, user, session: {token_id, expires_at}}`, the existing login response shape, only for a valid code and mapped user |

Use `{error: string}` for all failures. Both routes return 404
`oidc_disabled` if the feature is unconfigured, 401 `unauthorized` for
a missing, repeated or invalid transport credential, 400 `invalid_oidc_request`
for malformed JSON or fields, and 413 `invalid_oidc_request` for a body
over the cap. Start returns 429 `oidc_busy` with `Retry-After: 5` when the
attempt store is full. Complete returns 400 `oidc_invalid_state` for
invalid, expired, replayed or unbound state. A binding mismatch leaves the
live attempt available to the original browser until expiry. Complete returns
401 `oidc_login_failed` for
provider refusal, a rejected code or invalid claims, 403 `oidc_account_not_allowed`
for an unmapped/inactive Atlas user, and 502 `oidc_provider_unavailable` for
transport failure, timeout, or an unusable upstream response or non-auth
upstream HTTP error. Provider `error_description` never crosses the transport.
Flow Designer's new browser routes are `POST /auth/oidc/start` and
`GET /auth/oidc/callback`, both redirecting with HTTP 303. The callback
clears the binding cookie and returns no login JSON. Set `Referrer-Policy: no-referrer`
and `Cache-Control: no-store` on the browser redirects. Proxy logs must
omit the callback query string containing code and state.

Proposed environment-only setup is `ATLAS_OIDC_ISSUER`,
`ATLAS_OIDC_AUTHORIZATION_ENDPOINT`, `ATLAS_OIDC_TOKEN_ENDPOINT`,
`ATLAS_OIDC_CLIENT_ID`, `ATLAS_OIDC_CLIENT_SECRET`,
`ATLAS_OIDC_REDIRECT_URI` and `ATLAS_OIDC_TRANSPORT_SECRET`. The Flow
Designer server receives the same transport secret through its deployment
configuration. Optional `ATLAS_OIDC_CA_FILE` names a PEM CA bundle that
replaces the deployment's default CA roots for the token endpoint client
when set. With all Atlas OIDC variables unset the feature is disabled.
Reject partial or invalid configuration at startup, including a standalone
CA setting, an unreadable or invalid bundle, or a non-HTTPS issuer,
authorization endpoint, token endpoint or redirect URI. The operator pins
the provider endpoints, which may have different registered hosts. Dynamic
discovery and dynamic client registration are outside this profile.

Add `python3 -m atlas.admin oidc-link USERNAME --subject SUBJECT` and
`python3 -m atlas.admin oidc-unlink USERNAME`. Use the configured issuer.
Duplicate user/subject links fail without reassignment. Unlink removes
the binding and revokes that user's active `purpose=session` credentials
in the same transaction. API tokens retain their separate lifecycle.
Audit these CLI operations as `auth.oidc_linked` and `auth.oidc_unlinked`
with Atlas user IDs and without claims or secrets. No changes to the
workflow definition JSON schema or the existing public user object.
Add only the two new request/response contracts to OpenAPI.

## Migration and compatibility

The current `MIGRATIONS` tail is `_migration_018_audit_chain`. G1 takes
**019** and G4 takes **020**. Reserve the next planned step, **021**, for
G3 if it is implemented after them. At implementation append the next
free number after the actual tail. Define `oidc_user_links` with
`issuer TEXT NOT NULL`, `subject TEXT NOT NULL` and `user_id TEXT NOT NULL UNIQUE`
referencing `users(id) ON DELETE CASCADE`, with composite primary key
`(issuer, subject)`. Idempotent creation leaves all existing accounts
unlinked. The one-issuer config and mapping stay inside the instance.
No pending attempt or IdP tokens are persisted.

The configured-out deployment keeps the local sign-in, logout, `/api/me`,
API-token administration, and normal bearer calls byte-for-byte, apart
from existing dynamic values. With OIDC enabled, those same routes
keep their contracts. The SSO transport adds dedicated routes only.

## Alternatives considered

- **B — trusted reverse-proxy identity header.** Feasible when a deployment
  already authenticates at a gateway that strips incoming identity headers,
  injects a stable authenticated subject and is the only network path to
  Atlas. Atlas would need a protected ingress and would still map the user,
  manage its roles and issue its session. This adds a proxy integrity and
  configuration dependency to every supported deployment using B. Keep it
  available for a deployment whose security policy already mandates that
  boundary.
- **C — OIDC library in Flow Designer.** A library could validate signed
  ID tokens there, but it would make Flow Designer an identity verifier
  and require Atlas to trust Flow Designer assertions when issuing Atlas
  sessions. That conflicts with the existing transport-only architecture.
  Adding a JWT dependency in Atlas would likewise require revisiting
  the standard-library constraint.

## Threat-model delta and scope

Trust one operator-configured HTTPS provider and the CA trust store, the
private Flow Designer transport with its shared secret, its callback
binding, and the operator who links Atlas accounts. Option A trusts the
TLS connection to the IdP in place of verifying the ID-token signature.
A trusted TLS-inspecting proxy can assert any mapped identity, including
an Atlas admin. With the default system store, a certificate mis-issued
for the token-endpoint host by any trusted CA can give a party controlling
DNS or network routing that same authority. Pin a private or IdP-specific
CA bundle with `ATLAS_OIDC_CA_FILE` where the provider supports it, limiting
which CAs can authenticate the token endpoint. Exact redirect, state, nonce,
and PKCE protect the code exchange and bind it to the initiating
browser. An IdP outage or Atlas restart interrupts sign-in. An existing
Atlas session can outlive the IdP session or the IdP account's access unless
an operator revokes or disables Atlas access. Atlas does not independently
attest provider MFA or assurance level.

The [threat model](../specs/threat-model.md) currently calls worker callbacks
the one documented pre-auth exception to user bearer authorization. Local
password login also precedes that check in code and authenticates with the
user's password. Document OIDC start and complete as a second dedicated
carve-out alongside callbacks when G3 lands. The transport credential
limits who can allocate or consume attempts. A compromised transport or
an overload through legitimate Flow Designer start requests can still
exhaust the shared attempt store, causing new starts to receive 429 until
entries are consumed or expire.

Out of scope are generic JWT bearer auth, refresh or access-token forwarding,
IdP groups as Atlas RBAC, automatic account linking/provisioning, IdP
logout propagation, dynamic discovery, multiple IdPs per instance,
pooled tenancy, and SSO for the embedded operator console. New pre-auth
ingress and credential-handling assumptions belong in the threat model
before G3 review. This ADR is the design deliverable.

## Consequences

- Linked users get organisation sign-in with Atlas-managed permissions and
  normal sessions. Operators provision links and retain password recovery.
- Deployments must protect the IdP TLS trust path and provision a separate
  Flow Designer transport secret. A pinned private or IdP-specific CA
  bundle narrows the trust path and requires coordination when the IdP
  changes its issuing CA. Under system trust, a mis-issued certificate
  paired with DNS or routing control can expose any mapped Atlas account.
- Pending sign-ins are bounded and expire on restart. Gate environments
  need the OpenSSL CLI for an HTTPS fixture, while Atlas runtime keeps its
  standard-library dependency boundary.

## Enforcement and guarantee matrix

After acceptance and receipt of the IdP facts, add
`scripts/check_sso.py` to the compile and run lists in `scripts/gate.sh`.
Use a temporary DB, an ephemeral Atlas port, and a hermetic HTTPS mock
IdP with an ephemeral CA and leaf certificates generated offline by
`openssl` in the test's temporary directory (question 7). Configure
`ATLAS_OIDC_CA_FILE` so the Atlas test client trusts only that CA. Exercise
the outbound TLS path with a trusted, hostname-matching leaf, an untrusted
chain with a matching hostname, and a trusted chain with a mismatching
hostname. For the untrusted chain, make the alternate CA available through
the test process's default trust store to verify that the configured bundle
replaces those roots. Rejected connections must yield 502 and issue no Atlas
session. Assert startup rejection of an unreadable or invalid CA bundle.
Test the sole direct exchange path, exact redirect and pinned endpoint, missing, wrong,
expired and replayed state/binding, PKCE verifier, each claim check,
provider failure and invalid TLS, startup rejection for each non-HTTPS URL,
unmapped/disabled/deleted users, rename, role changes, and concurrent
unlink and callback. Check the existing session cap and expiry, local
logout, chained audit attribution, migration and local-admin access.
Check both transport routes for missing or wrong credentials, including
loopback requests with the bypass on. Rejected calls must leave attempt
capacity and existing attempts untouched. A wrong browser binding must
leave the attempt usable by a subsequent correctly bound request. Race
two correctly bound completions and require a single consumption.
Assert that no raw code, exchange secret or IdP token reaches responses,
audit, logs or the DB. The only credential issued to the transport is the
normal one-time Atlas session bearer.

Mutation-test dropping each issuer, audience, authorized-party, expiry,
issued-at, and nonce check, bypassing state consumption or browser
binding, consuming on mismatch, omitting PKCE, accepting a caller-supplied
token/redirect, bypassing either route's transport secret, disabling TLS
certificate validation or disabling hostname validation, merging default
roots into the configured CA bundle, and automatically linking on username.
Each mutation must fail the check before restoration.

GM-21 stays `not-guaranteed` at the ADR stage. After G3 and its hermetic
evidence, scope the row to configured instances, the selected provider
profile and mapped users, and move it to `enforced-atlas`. GM-06 and
GM-07 retain their levels with Atlas role and new audit evidence. GM-13
remains `declared` and GM-22 remains `enforced-atlas`. Update OpenAPI,
both API references and relevant bilingual docs with G3.
`scripts/check_docs.py` requires every matrix row to appear in both
status docs with identical ordered GM citations.

## Revisit trigger

Reopen if a deployment requires local ID-token signature validation or
cannot provide an unintercepted, correctly configured IdP trust path.
Revisit the transport if Flow Designer needs independent caller identities,
or the session policy if IdP logout or deprovisioning must revoke existing
Atlas sessions.

## Open questions for the owner

1. **Trust model.** The default is A. Atlas completes the code flow using the
   direct token endpoint's validated TLS. When `ATLAS_OIDC_CA_FILE` is unset,
   use system trust. Pin a private or IdP-specific CA bundle where supported
   to reduce the set of CAs that can assert the endpoint's identity. An
   alternative requiring a bundle for every deployment would narrow trust
   by default and require maintaining the file and coordinating CA changes.
   Choose B where a verified authenticating proxy is mandatory and the
   network can enforce it.
   Choose C only by reopening the transport-only rule and defining how
   Atlas trusts the other application's identity assertions.
2. **Issuer and client registration.** Confirm the HTTPS issuer, pinned
   authorization/token endpoints, client ID, secret delivery, exact
   Flow Designer redirect, and support for code flow with S256 PKCE,
   `client_secret_basic` and the registered ID-token profile. The default is
   one fixed confidential registration and `RS256` with the TLS trust
   decision above. A provider requiring discovery, another client
   authentication method, encryption, or local signature verification
   requires a revised profile. Without confirmed IdP facts G3 is parked.
3. **Username claim.** The default requires no username claim for login.
   Confirm whether the IdP supplies `preferred_username`, another named
   claim, or no useful username. A confirmed claim can assist provisioning
   or display. An absent or mutable claim leaves the pre-provisioned Atlas
   username authoritative. Every option uses issuer/subject for identity.
4. **Provisioning.** By default, pre-provision and explicitly bind an
   Atlas account. Approving first-login creation would need a verified
   admission rule, a least-privilege default role and account lifecycle,
   since IdP membership alone would otherwise create an Atlas account.
5. **Logout.** By default, revoke the Atlas session and clear the Flow
   Designer cookie. Choose provider logout if sign-out must also close
   the IdP session. That requires confirmation of the IdP endpoint,
   registered post-logout URI, logout hints, and the effect on other apps.
   Requirements for IdP-driven Atlas revocation would add a separate
   lifecycle channel. [OIDC RP-Initiated Logout](https://openid.net/specs/openid-connect-rpinitiated-1_0.html).
6. **Break-glass access.** By default, retain an Atlas local admin and the
   current local login routes. Limiting passwords to designated recovery
   accounts needs an Atlas policy and migration of existing accounts.
   Removing local admin sign-in requires a separate recovery mechanism
   and accepts loss of password fallback during an IdP outage.
7. **TLS certificate material for the hermetic check.** Generate ephemeral
   certificates at check time with the OpenSSL CLI. Accepting this default
   amends [governance plan §10](../plans/governance-proof-plan.md#10-gates),
   [AGENTS.md Verification](../../AGENTS.md#verification) and the
   [CI gate workflow](../../.github/workflows/ci.yml) when G3 lands. Those
   changes make `openssl` an explicit test-only prerequisite alongside
   Python 3.11+ and Node and ensure the CI gate provides it. This keeps the
   check hermetic and offline, avoids committed keys and exercises chain
   and hostname validation with real handshakes.
   Alternatively, commit a long-lived test CA and key (and server fixtures).
   That keeps the current gate prerequisites and publishes a test private
   key, creates secret-scanner exceptions, and requires expiry maintenance.
   A different offline runtime generator, such as a test-only X.509
   library, avoids committed keys and adds its own pinned tooling and
   installation burden. The proposed default makes `openssl` an explicit
   test-only prerequisite. Fail the check with a clear error if it is missing.
   [OpenSSL req documentation](https://docs.openssl.org/master/man1/openssl-req/).
8. **Pre-auth transport and attempt consumption.** Require the configured
   shared secret on both routes, checked with `hmac.compare_digest` before
   any attempt state is touched. This narrows who can reach the attempt
   store and requires secret provisioning and rotation on both servers.
   Network-only trust avoids a shared secret, but anyone who reaches Atlas
   can allocate attempts and the TCP peer key cannot distinguish users of
   the same proxy. For browser binding, keep an attempt on mismatch so the
   original browser can still complete. Consuming on mismatch would end
   that attempt immediately and let a mismatched caller invalidate the
   legitimate flow. The proposed default requires the transport secret
   and private TLS, and preserves a live attempt on a binding mismatch.
