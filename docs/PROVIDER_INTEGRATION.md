# Integrating an inference provider

Adapters are trusted Python code. Register an instance in `build_default_registry` in `app/providers/registry.py`. Use one stable key for the registry, provider name and status. Settings enumerates the registry. Keep credentials, model selection, fixed endpoint and transport setup on the server. Do not accept a browser-supplied endpoint or select a fallback.

## Minimal offline example

```python
from app.providers.base import InferenceProvider, InferenceResponse, ProviderStatus

class Example(InferenceProvider):
    name = "example"
    display_name = "Synthetic example"
    is_external = False

    def status(self):
        return ProviderStatus(self.name, self.display_name, False, True,
                              "example-v1", "Offline example only.")

    def generate(self, request):
        excerpts = request.context.excerpts
        if not excerpts:
            return InferenceResponse("Insufficient evidence.", self.name, "example-v1")
        first = excerpts[0]
        return InferenceResponse(f"{first.excerpt[:120]} [{first.source_label}]",
                                 self.name, "example-v1", (first.source_label,))
```

With question “Which gate?” and evidence “Gate seven.” labeled S1, this returns “Gate seven. [S1]”. The example quotes evidence without evaluating relevance. For registration add `"example": Example()` to the server registry. This example is not registered.

## Contract

- Implement side-effect-free `status()` and synchronous `generate(InferenceRequest)`. Status supplies safe display text, configuration availability, explicit model, external classification, capability names and output ceiling. The default capability is grounded text. Advertise token limiting, usage and truncation only when supported. A configured provider can still fail authentication.
- Any transmission outside the local trust boundary is external, including a personal hosted notebook. Preserve the preview and confirmation routes, single-use session binding, policy checks and nonblocking inference lock. Never contact the service for startup, status, search or preview.
- Requests carry a BuiltContext, output budget (32–2048) and timeout (1–120 seconds). Map only system_instruction and prompt_text to provider messages. The latter already includes any approved previous question and labeled evidence. Never serialize the context object, IDs, filenames, preferences or history. A diagnostic has synthetic text and zero excerpts.
- Return nonempty public answer text, stable provider/model identifiers, citation labels, optional finish reason, truncation flag and optional safe numeric token counts. Filter internal thoughts and blocked output. Routes independently parse citations and save warnings. Label membership cannot establish factual accuracy.
- Bound response bytes, reject redirects, use HTTPS for external inference and keep authentication in headers. Avoid retries. Raise ProviderConfigError, ProviderAuthError, ProviderRateLimitError, ProviderTimeoutError, ProviderNetworkError or ProviderResponseError with safe actionable messages. These messages may be saved. Never interpolate raw network exceptions, provider bodies or credentials. Include validated retry timing when available.
- Run `python -m pytest tests/test_provider_contract.py tests/test_providers_and_rag.py tests/test_batch1b_remediations.py`. Extend the parametrized contract fixture and use an injected transport. Check exact outgoing text, token and timeout propagation, no secret leakage, incomplete and oversized bodies, blocked responses, replays, stale settings, concurrent calls, deletion and recovery. Assert zero transport calls on refused requests.

## Future adapters

A Colab adapter would need a server-pinned authenticated HTTPS endpoint and explicit model identity. Treat notebook disconnects as failures requiring a fresh user decision. An OpenAI-compatible adapter would map the two context strings to system and user messages, normalize finish and usage fields, and classify the actual configured host by trust boundary. Keep a local runtime optional. Neither adapter is implemented.
