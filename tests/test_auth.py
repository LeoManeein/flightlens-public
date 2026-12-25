"""Cloudflare Access gate (server only). A local RSA key stands
in for Cloudflare's signing keys."""
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from flightlens import services
from flightlens.web.api import create_app
from flightlens.web.auth import AccessVerifier

TEAM, AUD = "example.cloudflareaccess.com", "aud-123"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class FakeJWKS:
    def get_signing_key_from_jwt(self, token):
        return type("K", (), {"key": KEY.public_key()})()


def token(aud=AUD, iss=f"https://{TEAM}", exp=60):
    now = int(time.time())
    return jwt.encode({"aud": aud, "iss": iss, "iat": now, "exp": now + exp, "email": "me@example.com"}, KEY, algorithm="RS256")


@pytest.fixture
def client(tmp_path):
    verifier = AccessVerifier(TEAM, AUD, jwks_client=FakeJWKS())
    return TestClient(create_app(services.Paths(tmp_path), require_access=True, verifier=verifier,
                                 owner_email="me@example.com"))


def test_health_is_open_everything_else_needs_access(client):
    assert client.get("/health").status_code == 200
    assert client.get("/api/trips").status_code == 403


def test_valid_token_passes_and_bad_ones_are_refused(client):
    assert client.get("/api/trips", headers={"Cf-Access-Jwt-Assertion": token()}).status_code == 200
    assert client.get("/api/trips", cookies={"CF_Authorization": token()}).status_code == 200
    for bad in (token(aud="other-app"), token(iss="https://evil.example"), token(exp=-10), "garbage"):
        assert client.get("/api/trips", headers={"Cf-Access-Jwt-Assertion": bad}).status_code == 403


def test_cross_site_writes_are_refused(client):
    h = {"Cf-Access-Jwt-Assertion": token()}
    r = client.put("/api/settings/budget", json={"monthly_cap": 1, "reserve": 0}, headers={**h, "Origin": "https://evil.example"})
    assert r.status_code == 403
    ok = client.put("/api/settings/budget", json={"monthly_cap": 250, "reserve": 40}, headers={**h, "Origin": "http://testserver"})
    assert ok.status_code == 200


def test_required_but_unconfigured_fails_closed(tmp_path):
    c = TestClient(create_app(services.Paths(tmp_path), require_access=True, verifier=None))
    assert c.get("/health").status_code == 200 and c.get("/api/trips").status_code == 503


def test_local_mode_needs_no_token(tmp_path):
    assert TestClient(create_app(services.Paths(tmp_path))).get("/api/trips").status_code == 200
