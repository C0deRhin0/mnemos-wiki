"""Restrict the MCP service to one OAuth subject."""

import json
from pathlib import Path
from urllib.parse import urlsplit

import anyio
import jwt
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from pydantic import BaseModel, ConfigDict, Field


READ_SCOPE = "mnemos:read"


class OwnerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    issuer: str = Field(min_length=1)
    jwks_url: str = Field(min_length=1)
    resource: str = Field(min_length=1)
    owner_subject: str = Field(min_length=1)
    client_ids: tuple[str, ...] = Field(min_length=1)

    def validate_urls(self) -> None:
        for value in (self.issuer, self.jwks_url, self.resource):
            url = urlsplit(value)
            if (
                url.username is not None
                or url.password is not None
                or url.query
                or url.fragment
                or not url.hostname
                or (url.scheme != "https" and (url.scheme, url.hostname) != ("http", "127.0.0.1"))
            ):
                raise ValueError(
                    "OAuth URLs must use HTTPS or the isolated IPv4 loopback test address"
                )
        if urlsplit(self.issuer).netloc != urlsplit(self.jwks_url).netloc:
            raise ValueError("The JWKS URL must use the configured issuer's authority")
        if urlsplit(self.issuer).scheme != urlsplit(self.jwks_url).scheme:
            raise ValueError("The JWKS URL must use the configured issuer's scheme")
        if urlsplit(self.resource).path != "/mcp":
            raise ValueError("The protected resource must point to /mcp")


class OwnerVerifier:
    def __init__(self, config: OwnerConfig):
        self.config = config
        self.keys = jwt.PyJWKClient(config.jwks_url, lifespan=60, timeout=3)
        self.key_lookup = anyio.CapacityLimiter(2)

    async def verify_token(self, token: str) -> AccessToken | None:
        if len(token) > 8192:
            return None
        try:
            header = jwt.get_unverified_header(token)
            if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
                return None
            keys = await anyio.to_thread.run_sync(
                self.keys.get_signing_keys, limiter=self.key_lookup
            )
            key = next((item for item in keys if item.key_id == header["kid"]), None)
            if key is None:
                return None
            claims = jwt.decode(
                token,
                key.key,
                algorithms=["RS256"],
                issuer=self.config.issuer,
                audience=self.config.resource,
                options={"require": ["iss", "aud", "exp", "iat", "sub"]},
            )
        except (jwt.PyJWTError, OSError, ValueError, TypeError, OverflowError):
            return None

        client_id = claims.get("azp")
        scope = claims.get("scope")
        if (
            claims["sub"] != self.config.owner_subject
            or claims["aud"] not in (self.config.resource, [self.config.resource])
            or claims.get("typ") != "Bearer"
            or client_id not in self.config.client_ids
            or not isinstance(scope, str)
            or READ_SCOPE not in scope.split()
        ):
            return None
        return AccessToken(
            token=token,
            client_id=client_id,
            scopes=scope.split(),
            expires_at=int(claims["exp"]),
            resource=self.config.resource,
            subject=claims["sub"],
        )


def owner_oauth(path: Path) -> tuple[AuthSettings, OwnerVerifier]:
    config = OwnerConfig.model_validate(json.loads(path.read_text(encoding="utf-8")))
    config.validate_urls()
    return (
        AuthSettings(
            issuer_url=config.issuer,
            resource_server_url=config.resource,
            required_scopes=[READ_SCOPE],
            validate_token_resource=True,
        ),
        OwnerVerifier(config),
    )
