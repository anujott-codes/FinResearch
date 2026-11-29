import asyncio

import pytest
from pydantic import ValidationError

from app.core import security
from app.schemas.auth import Registration


def test_registration_normalizes_only_email() -> None:
    password = "  mixed CASE password  "
    request = Registration(email="  USER@Example.COM ", password=password)
    assert request.email == "user@example.com"
    assert request.password.get_secret_value() == password
    for invalid in ("x" * 14, "x" * 129):
        with pytest.raises(ValidationError):
            Registration(email="user@example.com", password=invalid)


def test_argon2id_password_verification() -> None:
    async def run() -> None:
        digest = await security.hash_password("  exact password  ")
        assert digest.startswith("$argon2id$")
        assert await security.verify_password(digest, "  exact password  ")
        assert not await security.verify_password(digest, "exact password")

    asyncio.run(run())
