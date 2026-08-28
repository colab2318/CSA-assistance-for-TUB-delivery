"""Azure OpenAI chat client implementing the generator's ChatClient protocol.

Auth precedence:
  1. If AZURE_OPENAI_API_KEY is set -> API key auth (useful for local dev).
  2. Otherwise -> AAD bearer token via azure-identity (DefaultAzureCredential).

Uses JSON mode (response_format=json_object) so the generator can parse the reply
deterministically.
"""

from __future__ import annotations

import logging
import os
from functools import lru_cache

from azure.identity import (
    AzureCliCredential,
    ChainedTokenCredential,
    DefaultAzureCredential,
    get_bearer_token_provider,
)
from openai import AzureOpenAI

from .errors import AuthError, GenerationError

log = logging.getLogger(__name__)

_AOAI_SCOPE = "https://cognitiveservices.azure.com/.default"


def _require_env(name: str) -> str:
    val = os.getenv(name)
    if not val:
        raise AuthError(f"missing required env var: {name}")
    return val


def _build_credential() -> ChainedTokenCredential | DefaultAzureCredential:
    """Build a credential pinned to the AOAI resource's home tenant when known.

    Azure OpenAI rejects bearer tokens whose tenant claim doesn't match the resource's
    tenant with: 'Tenant provided in token does not match resource token'. When the
    user's default `az` context is in a different tenant than the AOAI resource, the
    call fails. AZURE_OPENAI_TENANT_ID (or AAD_TENANT_ID) lets us force the right one.
    """
    tenant_id = (
        os.getenv("AZURE_OPENAI_TENANT_ID")
        or os.getenv("AAD_TENANT_ID")
        or ""
    ).strip()
    subscription_id = (os.getenv("AZURE_OPENAI_SUBSCRIPTION_ID") or "").strip()
    placeholders = {"", "<your-home-tenant-guid>", "<your-aad-tenant-id>"}
    if tenant_id and tenant_id not in placeholders:
        # AzureCliCredential picks the user from the active `az account` context. If the
        # user has switched the default subscription to a different tenant (e.g. to talk
        # to SharePoint in corp), the CLI's active user no longer exists in the AOAI
        # tenant and token issuance fails with AADSTS90072. Pinning a subscription that
        # lives in the AOAI tenant forces the CLI to use the right user for this call.
        # NOTE: the `az` CLI rejects passing BOTH --tenant and --subscription; prefer
        # subscription when supplied (it implies the tenant unambiguously).
        if subscription_id and subscription_id not in placeholders:
            log.info("AOAI credential pinned to sub=%s", subscription_id[:8] + "...")
            return ChainedTokenCredential(AzureCliCredential(subscription=subscription_id))
        log.info("AOAI credential pinned to tenant=%s", tenant_id[:8] + "...")
        return ChainedTokenCredential(AzureCliCredential(tenant_id=tenant_id))
    return DefaultAzureCredential()


@lru_cache(maxsize=1)
def _client() -> tuple[AzureOpenAI, str, str]:
    endpoint = _require_env("AZURE_OPENAI_ENDPOINT")
    deployment = _require_env("AZURE_OPENAI_DEPLOYMENT")
    api_version = os.getenv("AZURE_OPENAI_API_VERSION", "2024-10-21")

    api_key = os.getenv("AZURE_OPENAI_API_KEY")
    if api_key:
        log.info("AOAI auth mode=api_key endpoint=set deployment=set")
        return (
            AzureOpenAI(api_key=api_key, azure_endpoint=endpoint, api_version=api_version),
            deployment,
            api_version,
        )

    log.info("AOAI auth mode=aad endpoint=set deployment=set")
    token_provider = get_bearer_token_provider(_build_credential(), _AOAI_SCOPE)
    return (
        AzureOpenAI(
            azure_ad_token_provider=token_provider,
            azure_endpoint=endpoint,
            api_version=api_version,
        ),
        deployment,
        api_version,
    )


class AzureOpenAIChatClient:
    """Adapts AzureOpenAI to the generator.ChatClient protocol."""

    def __init__(self, deployment: str | None = None) -> None:
        client, default_deployment, _ = _client()
        self._client = client
        self._deployment = deployment or default_deployment

    def complete_json(self, system: str, user: str, *, temperature: float = 0.3) -> str:
        try:
            resp = self._client.chat.completions.create(
                model=self._deployment,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                temperature=temperature,
                response_format={"type": "json_object"},
            )
        except Exception as e:
            # Surface the underlying error class + a short message snippet so the
            # caller (and the run log) can distinguish auth/tenant/deployment issues
            # from real connectivity errors. Avoid logging the full body.
            msg = str(e)
            log.warning("AOAI call failed: %s: %s", type(e).__name__, msg[:300])
            raise GenerationError(f"AOAI call failed: {type(e).__name__}: {msg[:200]}") from e
        content = resp.choices[0].message.content if resp.choices else None
        if not content:
            raise GenerationError("AOAI returned empty content")
        return content

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.4,
        max_tokens: int | None = 800,
    ) -> str:
        """Plain-text chat completion (no JSON enforcement). Used by the Review-page assistant."""
        # Newer Azure OpenAI models (gpt-5 family, o-series) reject `max_tokens` and require
        # `max_completion_tokens`. Try the modern name first, fall back to the legacy one.
        base_kwargs: dict[str, object] = {
            "model": self._deployment,
            "messages": messages,
            "temperature": temperature,
        }
        try:
            kwargs = dict(base_kwargs)
            if max_tokens is not None:
                kwargs["max_completion_tokens"] = max_tokens
            resp = self._client.chat.completions.create(**kwargs)  # type: ignore[arg-type]
        except Exception as e:
            msg = str(e)
            # Some older deployments don't know `max_completion_tokens` yet.
            if max_tokens is not None and "max_completion_tokens" in msg and "max_tokens" in msg:
                try:
                    kwargs = dict(base_kwargs)
                    kwargs["max_tokens"] = max_tokens
                    resp = self._client.chat.completions.create(**kwargs)  # type: ignore[arg-type]
                except Exception as e2:
                    msg2 = str(e2)
                    log.warning("AOAI chat call failed: %s: %s", type(e2).__name__, msg2[:300])
                    raise GenerationError(f"AOAI call failed: {type(e2).__name__}: {msg2[:200]}") from e2
            else:
                log.warning("AOAI chat call failed: %s: %s", type(e).__name__, msg[:300])
                raise GenerationError(f"AOAI call failed: {type(e).__name__}: {msg[:200]}") from e
        content = resp.choices[0].message.content if resp.choices else None
        if not content:
            raise GenerationError("AOAI returned empty content")
        return content


class AzureOpenAIEmbeddingsClient:
    """AOAI embeddings client. Uses AZURE_OPENAI_EMBEDDING_DEPLOYMENT env var."""

    def __init__(self, deployment: str | None = None) -> None:
        client, _, _ = _client()
        self._client = client
        self._deployment = deployment or os.getenv(
            "AZURE_OPENAI_EMBEDDING_DEPLOYMENT", "text-embedding-3-small"
        )

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        try:
            resp = self._client.embeddings.create(model=self._deployment, input=texts)
        except Exception as e:
            msg = str(e)
            log.warning("AOAI embeddings call failed: %s: %s", type(e).__name__, msg[:300])
            raise GenerationError(
                f"AOAI embeddings call failed: {type(e).__name__}: {msg[:200]}"
            ) from e
        return [d.embedding for d in resp.data]
