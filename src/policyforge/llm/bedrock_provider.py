"""Calls a model hosted on Amazon Bedrock via its Converse API, which uses
the same request/response shape regardless of which underlying model
provider (Anthropic, Meta, Amazon, etc.) is serving the model — nothing
provider-specific to special-case here.

Auth deliberately isn't an `api_key_env` like AnthropicProvider: Bedrock
uses AWS's standard credential chain (environment variables, `~/.aws/
credentials`, an IAM role, ...) via `boto3`, so there's no single key to
name in config.yaml. Configure credentials the normal AWS way; this
provider only needs a region and a model ID.
"""

from __future__ import annotations

from ..config import ProviderSetupError
from . import ceiling
from .base import LLMProvider, LLMResponse, recordable_endpoint

#: What botocore raises when its credential chain finds nothing, finds half a key,
#: or can't read what it found. By name, parents included, since boto3 is an extra.
_CREDENTIAL_FAILURES = frozenset(
    {
        "ConfigNotFound",
        "ConfigParseError",
        "CredentialRetrievalError",
        "InvalidConfigError",
        "InvalidDefaultsMode",
        "InvalidRetryConfigurationError",
        "LoginError",
        "MetadataRetrievalError",
        "NoAuthTokenError",
        "NoCredentialsError",
        "PartialCredentialsError",
        "ProfileNotFound",
        "RefreshWithMFAUnsupportedError",
        "SSOError",
        "TokenRetrievalError",
        "UnknownCredentialError",
        "UnknownTokenProviderError",
    }
)
#: What the chain's own steps raise with no botocore class around it: a
#: `credential_process` that isn't installed or doesn't print JSON, a web identity
#: token file that isn't there. A damaged install's data file reads the same, and says
#: which file.
_CHAIN_STEP_FAILURES = frozenset({"FileNotFoundError", "JSONDecodeError", "PermissionError"})
#: What botocore raises when the request never reached the endpoint.
_ENDPOINT_FAILURES = frozenset({"ConnectTimeoutError", "EndpointConnectionError"})


def _setup_failure(exc: BaseException) -> ProviderSetupError | None:
    """One line for a credential chain that failed or an endpoint out of reach, None
    for anything else (789).

    boto3 says a credential failure at the client's construction or only at the first
    request, so both sites ask. An answer from AWS itself, such as an expired token, is
    a `ClientError` and not one of these.
    """
    names = {cls.__name__ for cls in type(exc).__mro__}
    if "NoCredentialsError" in names:
        return ProviderSetupError(
            "AWS credentials were not found for the bedrock provider. boto3 looks in the "
            "environment (AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY), the shared credentials "
            "file (~/.aws/credentials), a profile (AWS_PROFILE), and an instance role."
        )
    if names & (_CREDENTIAL_FAILURES | _CHAIN_STEP_FAILURES):
        return _could_not_read(exc)
    if names & _ENDPOINT_FAILURES:
        # botocore's message names the endpoint and which of the two it was.
        return ProviderSetupError(f"The bedrock provider could not reach AWS: {_on_one_line(exc)}")
    return None


def _could_not_read(exc: BaseException) -> ProviderSetupError:
    return ProviderSetupError(
        "AWS credentials or configuration could not be read for the bedrock provider: "
        + _on_one_line(exc)
    )


def _on_one_line(exc: BaseException) -> str:
    """A `credential_process` says what it likes on stderr, and botocore quotes it."""
    return " ".join(str(exc).split())


def _is_rejection(exc: BaseException) -> bool:
    """A botocore ClientError carrying a ValidationException, by name.

    `exc.response["Error"]["Code"]` is how botocore says which error it was;
    the class name check covers a ValidationException raised directly by a
    fake or a newer SDK.
    """
    if type(exc).__name__ == "ValidationException":
        return True
    if type(exc).__name__ != "ClientError":
        return False
    error = (getattr(exc, "response", None) or {}).get("Error") or {}
    return error.get("Code") == "ValidationException"


def _read_of(usage: dict) -> int | None:
    """`inputTokens` with the cache reads and writes added (601); None when
    `inputTokens` is not given."""
    names = ("inputTokens", "cacheReadInputTokens", "cacheWriteInputTokens")
    counts = [usage.get(name) for name in names]
    if isinstance(counts[0], bool) or not isinstance(counts[0], int):
        return None
    return sum(c for c in counts if isinstance(c, int) and not isinstance(c, bool))


class BedrockProvider(LLMProvider):
    """Calls a model on Amazon Bedrock via the Converse API.

    Requires the `boto3` package — install with
    `pip install "policyforge[bedrock]"` — and AWS credentials configured
    through boto3's normal credential chain, never a literal key in
    config.yaml.
    """

    def __init__(
        self,
        *,
        model: str,
        region: str = "us-east-1",
        client=None,
        region_setting: str = "llm.region",
    ):
        self.model = model
        self.region = region
        if client is not None:
            # Dependency injection point for tests, so exercising the
            # request/response handling below doesn't require boto3 (or
            # live AWS credentials) to be installed.
            self._client = client
            return
        try:
            import boto3
        except ImportError as exc:
            raise ProviderSetupError(
                "The 'boto3' package is required for the bedrock provider. "
                'Install it with: pip install "policyforge[bedrock]"'
            ) from exc
        try:
            self._client = boto3.client("bedrock-runtime", region_name=region)
        except Exception as exc:
            if type(exc).__name__ == "InvalidRegionError":
                raise ProviderSetupError(
                    f"{region_setting} must be an AWS region name such as us-east-1, "
                    f"not {region!r}."
                ) from exc
            failure = _setup_failure(exc)
            if failure is None and type(exc) is ValueError:
                # Building the client reads no reply, so this is a setting it can't use:
                # an endpoint it can't parse, from `AWS_ENDPOINT_URL` or a region with a
                # newline in it, a number such as `AWS_MAX_ATTEMPTS`, whose message names
                # no setting, or a container credentials URI on a host botocore refuses.
                failure = _could_not_read(exc)
            if failure is None:
                raise
            raise failure from exc

    def generate(
        self,
        *,
        system: str,
        prompt: str,
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> LLMResponse:
        try:
            response = self._client.converse(
                modelId=self.model,
                system=[{"text": system}],
                messages=[{"role": "user", "content": [{"text": prompt}]}],
                inferenceConfig={"maxTokens": max_tokens, "temperature": temperature},
            )
        except Exception as exc:
            failure = _setup_failure(exc)
            if failure is not None:
                raise failure from exc
            # botocore raises `ClientError` for a validation failure — a
            # maxTokens above the model's cap arrives as code
            # ValidationException — and boto3 is an extra, so the class is
            # matched by name rather than imported. Anything else is re-raised
            # untouched: a throttle is not a rejection of the request as
            # written.
            if not _is_rejection(exc):
                raise
            from .base import ProviderRejected

            raise ProviderRejected(str(exc), model=self.model) from exc
        text = "".join(
            block["text"] for block in response["output"]["message"]["content"] if "text" in block
        )
        usage = response.get("usage", {})
        return LLMResponse(
            text=text,
            model=self.model,
            input_tokens=usage.get("inputTokens"),
            output_tokens=usage.get("outputTokens"),
            # The same three facts the Anthropic providers now carry, under
            # Converse's own names. `stopReason` is how a truncated reply
            # says so, and without it a cut-off document is indistinguishable
            # from a finished one.
            stop_reason=response.get("stopReason"),
            cached_input_tokens=usage.get("cacheReadInputTokens"),
            request_id=(response.get("ResponseMetadata") or {}).get("RequestId"),
            # The endpoint boto3 resolved for this client (#328), overrides
            # such as AWS_ENDPOINT_URL included.
            endpoint=recordable_endpoint(
                getattr(getattr(self._client, "meta", None), "endpoint_url", None)
            ),
            # Every prompt token read (601): Converse counts cache reads and
            # writes apart from `inputTokens`, as Anthropic's API does.
            prompt_tokens_read=_read_of(usage),
        )

    def max_output_tokens(self) -> int | None:
        """The model's published output ceiling, or None if none is published.

        `effort` re-sends a cut answer to it (801). Not on `LLMProvider`, for the
        reason `LiteLLMProvider` gives.
        """
        return ceiling.published_output_ceiling(self.model)
