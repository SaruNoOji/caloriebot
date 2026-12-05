"""Settings errors never echo the offending value: a key pasted into the wrong variable stays secret."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.config import Settings
from tests.conftest import U1, U2

SECRET = "sk-very-secret-value-0123456789"


def test_validation_error_hides_input():
    with pytest.raises(ValidationError) as e:
        Settings(_env_file=None, telegram_bot_token="t", allowed_user_ids=[U1, U2], owner_id=U1,
                 ai_api_key="k", ai_base_url=SECRET)
    assert "AI_BASE_URL must start with https://" in str(e.value)
    assert SECRET not in str(e.value) and "very-secret" not in str(e.value)
