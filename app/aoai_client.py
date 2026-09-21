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
from openai import AzureOpenAI, OpenAI

from .errors import AuthError, GenerationError

log = logging.getLogger(__name__)

_AOAI_SCOPE = "https://cognitiveservices.azure.com/.default"
_FOUNDRY_SCOPE = "https://ai.azure.com/.default"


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


def _is_foundry_v1_endpoint(endpoint: str) -> bool:
    return endpoint.rstrip("/").endswith("/openai/v1")


def _gateway_config() -> tuple[str, str] | None:
    endpoint = (os.getenv("AI_GATEWAY_ENDPOINT") or "").strip()
    subscription_key = (os.getenv("AI_GATEWAY_SUBSCRIPTION_KEY") or "").strip()
    if bool(endpoint) != bool(subscription_key):
        raise AuthError(
            "AI_GATEWAY_ENDPOINT and AI_GATEWAY_SUBSCRIPTION_KEY must be configured together"
        )
    return (endpoint, subscription_key) if endpoint else None


@lru_cache(maxsize=1)
def _client() -> tuple[AzureOpenAI | OpenAI, str, str, bool]:
    deployment = _require_env("AZURE_OPENAI_DEPLOYMENT")
    api_version = os.getenv("AZURE_OPENAI_API_VERSION", "2024-10-21")
    gateway = _gateway_config()
    endpoint = gateway[0] if gateway else _require_env("AZURE_OPENAI_ENDPOINT")
    foundry_v1 = _is_foundry_v1_endpoint(endpoint)

    if gateway:
        subscription_headers = {"Ocp-Apim-Subscription-Key": gateway[1]}
        log.info("AOAI auth mode=apim_subscription_key endpoint=gateway deployment=set")
        if foundry_v1:
            return (
                OpenAI(
                    base_url=endpoint.rstrip("/"),
                    default_headers=subscription_headers,
                    _enforce_credentials=False,
                ),
                deployment,
                "v1",
                True,
            )
        return (
            AzureOpenAI(
                api_key=gateway[1],
                azure_endpoint=endpoint,
                api_version=api_version,
                default_headers=subscription_headers,
            ),
            deployment,
            api_version,
            False,
        )

    api_key = os.getenv("AZURE_OPENAI_API_KEY")
    if foundry_v1:
        credential = api_key or get_bearer_token_provider(_build_credential(), _FOUNDRY_SCOPE)
        auth_mode = "api_key" if api_key else "aad"
        log.info("AOAI auth mode=%s api=responses endpoint=set deployment=set", auth_mode)
        return OpenAI(api_key=credential, base_url=endpoint.rstrip("/")), deployment, "v1", True
    if api_key:
        log.info("AOAI auth mode=api_key endpoint=set deployment=set")
        return (
            AzureOpenAI(api_key=api_key, azure_endpoint=endpoint, api_version=api_version),
            deployment,
            api_version,
            False,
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
        False,
    )


class AzureOpenAIChatClient:
    """Adapts AzureOpenAI to the generator.ChatClient protocol."""

    def __init__(self, deployment: str | None = None) -> None:
        client, default_deployment, _, foundry_v1 = _client()
        self._client = client
        self._deployment = deployment or default_deployment
        self._foundry_v1 = foundry_v1

    def complete_json(self, system: str, user: str, *, temperature: float = 0.3) -> str:
        try:
            if self._foundry_v1:
                kwargs: dict[str, object] = {
                    "model": self._deployment,
                    "instructions": system,
                    "input": f"Return the response as JSON.\n\n{user}",
                    "text": {"format": {"type": "json_object"}},
                }
                resp = self._client.responses.create(**kwargs)  # type: ignore[arg-type]
                content = resp.output_text
            else:
                resp = self._client.chat.completions.create(
                    model=self._deployment,
                    messages=[
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ],
                    temperature=temperature,
                    response_format={"type": "json_object"},
                )
                content = resp.choices[0].message.content if resp.choices else None
        except Exception as e:
            # Surface the underlying error class + a short message snippet so the
            # caller (and the run log) can distinguish auth/tenant/deployment issues
            # from real connectivity errors. Avoid logging the full body.
            msg = str(e)
            log.warning("AOAI call failed: %s: %s", type(e).__name__, msg[:300])
            raise GenerationError(f"AOAI call failed: {type(e).__name__}: {msg[:200]}") from e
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
            if self._foundry_v1:
                instructions = "\n\n".join(
                    message["content"] for message in messages if message["role"] == "system"
                )
                response_input = [message for message in messages if message["role"] != "system"]
                kwargs = {
                    "model": self._deployment,
                    "input": response_input,
                }
                if instructions:
                    kwargs["instructions"] = instructions
                if max_tokens is not None:
                    kwargs["max_output_tokens"] = max_tokens
                response = self._client.responses.create(**kwargs)  # type: ignore[arg-type]
                if not response.output_text:
                    raise GenerationError("AOAI returned empty content")
                return response.output_text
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
        client, _, _, _ = _client()
        self._client = client
        self._deployment = deployment or _require_env("AZURE_OPENAI_EMBEDDING_DEPLOYMENT")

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
