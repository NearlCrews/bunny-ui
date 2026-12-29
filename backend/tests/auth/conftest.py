"""Reuse the private PostgreSQL schema and real maintained password library."""

import pytest
from bunnyui.domain.auth import digest
from bunnyui.security.passwords import Argon2Passwords
from bunnyui.services.auth import AuthService
from bunnyui.storage.auth import PostgresAuthRepository
from bunnyui.storage.database import Database

from .support import SETUP_TOKEN, AuthContext, Clock


@pytest.fixture
def auth(database: Database) -> AuthContext:
    repository, passwords, clock = PostgresAuthRepository(database), Argon2Passwords(), Clock()
    service = AuthService(repository, passwords, digest(SETUP_TOKEN), clock)
    return AuthContext(service, repository, database, passwords, clock)
