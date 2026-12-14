import hashlib, hmac, pytest
from harness.auth import verify, AuthError

S = "sekret"; BODY = b'{"a":1}'

def sig(t, body=BODY, s=S):
    return f"t={t},v1=" + hmac.new(s.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()

def test_ok():
    verify(S, f"Bearer {S}", sig(1000), BODY, now=1000)

def test_bad_sig():
    with pytest.raises(AuthError): verify(S, f"Bearer {S}", sig(1000, s="x"), BODY, now=1000)

def test_stale():
    with pytest.raises(AuthError): verify(S, f"Bearer {S}", sig(1000), BODY, now=5000)

def test_bad_bearer():
    with pytest.raises(AuthError): verify(S, "Bearer no", sig(1000), BODY, now=1000)

def test_tampered_body():
    with pytest.raises(AuthError): verify(S, f"Bearer {S}", sig(1000), b"{}", now=1000)
