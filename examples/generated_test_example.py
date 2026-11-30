"""Illustrative compiler output; actual generated files include a full scenario list."""

import pytest
import requests


@pytest.mark.parametrize(
    "payload,expected",
    [
        ({"name": "desk lamp", "price": 25.0, "category": "home", "stock": 12}, [201]),
        ({"name": "desk lamp", "price": -0.99, "category": "home", "stock": 12}, [400, 422]),
    ],
)
def test_create_product(payload: dict, expected: list[int], base_url: str,
                        http_session: requests.Session) -> None:
    response = http_session.post(
        base_url + "/products", json=payload, timeout=10, allow_redirects=False
    )
    assert response.status_code in expected
