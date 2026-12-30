"""Warden exceptions."""

from __future__ import annotations


class WardenError(Exception):
    """Base class for all Warden errors."""


class TokenInvalid(WardenError):
    """Token signature is invalid or malformed."""


class TokenExpired(WardenError):
    """Token has passed its expiry time."""


class UnknownSigningKey(TokenInvalid):
    """Token names a signing key the caller doesn't have; its copy of the keys may be old."""
