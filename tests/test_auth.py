import base64
import pytest
from harness.core.auth import verify, sign, AuthError

S = "sekret"; BODY = b'{"a":1}'
WS = "whsec_" + base64.b64encode(b"0123456789abcdef").decode()


def test_ok():
    verify(S, "m1", "1000", sign(S, "m1", 1000, BODY), BODY, now=1000)

def test_whsec_secret_and_multi_signature():
    sig = "v1,AAAA " + sign(WS, "m1", 1000, BODY)
    verify(WS, "m1", "1000", sig, BODY, now=1000)

def test_known_vector_format():
    assert sign(WS, "m1", 1000, BODY).startswith("v1,")

def test_bad_sig():
    with pytest.raises(AuthError): verify(S, "m1", "1000", sign("x", "m1", 1000, BODY), BODY, now=1000)

def test_stale():
    with pytest.raises(AuthError): verify(S, "m1", "1000", sign(S, "m1", 1000, BODY), BODY, now=1000 + 301)

def test_id_is_signed():
    with pytest.raises(AuthError): verify(S, "m2", "1000", sign(S, "m1", 1000, BODY), BODY, now=1000)

def test_tampered_body():
    with pytest.raises(AuthError): verify(S, "m1", "1000", sign(S, "m1", 1000, BODY), b"{}", now=1000)

def test_missing_headers():
    with pytest.raises(AuthError): verify(S, "", "", "", BODY)
