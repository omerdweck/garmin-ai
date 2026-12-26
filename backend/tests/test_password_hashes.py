"""Hashes already in the database must keep verifying, whatever the library versions."""

import pytest

from app.core.security import hash_password, verify_password

# Made once with passlib 1.7.4 and bcrypt 4.0.1, the versions production has used.
STORED = {
    "correct horse battery": "$2b$12$y5dUQm3UqYnQiVjNWLtKtOvq6ctXpRk.NkrLC/MqaEzuUf9fpZIZC",
    "סיסמה ארוכה מאוד": "$2b$12$Z4X5OxQs.i9pccW77bcTmOr4DdFPMzb4DB21HWYuyMf4nq1KqXvOi",
}


@pytest.mark.parametrize("password, stored", STORED.items())
def test_a_stored_hash_still_verifies(password, stored):
    assert verify_password(password, stored)
    assert not verify_password(password + "x", stored)


def test_a_new_hash_is_salted_bcrypt():
    first, second = hash_password("correct horse battery"), hash_password("correct horse battery")
    assert first.startswith("$2b$12$") and first != second
