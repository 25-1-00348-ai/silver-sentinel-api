def envelope(response, op):
    """Assert the one response shape and return its data."""
    body = response.get_json()
    assert set(body) == {"data", "feedback"}
    assert body["feedback"] == {"opCode": op.code, "message": op.message}
    assert response.status_code == op.status
    return body["data"]
