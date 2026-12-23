"""Cloudflare Access JWT check. Fails closed: without CF_ACCESS_AUD / CF_ACCESS_TEAM_DOMAIN
every page but /health answers 503, never an unauthenticated 200.

Access adds `Cf-Access-Jwt-Assertion` (and the `CF_Authorization` cookie) to each request it
lets through; the token is verified here against the team's signing keys, audience and issuer,
so a request reaching the origin without passing Access (or with a token for another app) is
refused even if the tunnel were misconfigured.
"""

import os

import jwt


class AccessVerifier:
    def __init__(self, team_domain: str, aud: str, jwks_client: jwt.PyJWKClient | None = None):
        self.issuer = f"https://{team_domain}"
        self.aud = aud
        self.jwks = jwks_client or jwt.PyJWKClient(f"{self.issuer}/cdn-cgi/access/certs", lifespan=3600)

    def verify(self, token: str) -> dict:
        key = self.jwks.get_signing_key_from_jwt(token).key
        return jwt.decode(token, key, algorithms=["RS256"], audience=self.aud, issuer=self.issuer,
                          options={"require": ["exp", "iat", "aud", "iss"]})


def from_env() -> AccessVerifier | None:
    team, aud = os.environ.get("CF_ACCESS_TEAM_DOMAIN"), os.environ.get("CF_ACCESS_AUD")
    return AccessVerifier(team, aud) if team and aud else None
