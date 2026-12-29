# Relay provider API and web SDK

Paths below use the `/api` prefix. JSON examples use an offline relay and a memory secret store.
Examples are independent, with short lists and illustrative timing. Provider keys are write-only.
Use `web.settings.providers.relay_note` in the add dialog.

## Provider status and mutations

`POST /providers` via `addProvider(body)` accepts the existing optional `preset`, `label`, `region`,
`enabled`, `replace` and `self_hosted` flags. Give a new relay its own ID and `kind`.

```json
{
  "id": "alpha",
  "kind": "openai-compatible",
  "base_url": "http://127.0.0.1:18765/alpha/v1",
  "price_multiplier": 0.2,
  "model_prices": {
    "foo-1": {
      "input": 7.2,
      "output": 14.4,
      "cache_read": null,
      "cache_write": null,
      "currency": "CNY"
    }
  },
  "api_key": "<entered key>"
}
```

The 201 response is a `ProviderInfo`. `custom` is true for configured remote providers without a
preset. `model_prices` holds the user's original units. Both required rates and both optional
cache rates are finite and nonnegative per million tokens. A new or changed entry whose
`cache_read` exceeds `input` is refused (422), as is a change of `currency` that leaves a stored
cache rate out (send it in the new currency, or `null`).
Currency defaults to USD.

```json
{
  "id": "alpha",
  "label": "alpha",
  "preset": null,
  "kind": "openai-compatible",
  "protocol": "openai-chat",
  "native": null,
  "region": null,
  "base_url": "http://127.0.0.1:18765/alpha/v1",
  "hosts": [
    "127.0.0.1"
  ],
  "enabled": true,
  "custom": true,
  "price_multiplier": 0.2,
  "model_prices": {
    "foo-1": {
      "input": 7.2,
      "output": 14.4,
      "cache_read": null,
      "cache_write": null,
      "currency": "CNY"
    }
  },
  "configured": true,
  "local": false,
  "locality": "remote",
  "zero_data_retention": false,
  "zdr": false,
  "self_hosted": false,
  "self_hosted_issue": null,
  "can_self_host": true,
  "server_host": null,
  "keyless": false,
  "key_ref": "alpha",
  "key_present": true,
  "key_source": "memory",
  "ready": true,
  "problem": null,
  "base_url_verified": null,
  "data_policy": null,
  "max_concurrent": 8,
  "requests_per_minute": null
}
```

`PATCH /providers/alpha` via `editProvider("alpha", body)` edits only submitted fields.
`kind` cannot be cleared. Clear `base_url` only if the provider has a default endpoint.
Use `null` for the default label, region or multiplier. `model_prices` replaces the set of
priced models, and `null` or `{}` clears it. Keep unrelated entries when editing one price. For a
model already in `model_prices`, omitting `cache_read`, `cache_write` or `currency` preserves the
stored value; pass `null` for `cache_read` / `cache_write` to clear it, or omit the model id to
clear its whole entry.
Changing the host invalidates the old self-hosting confirmation and clears `zero_data_retention`.
The stored key and headers stay and go to the new address. A Gemini base URL is saved without its
`/v1beta`, which the SDK adds.

```json
{
  "label": "A",
  "kind": "openai-compatible",
  "base_url": "http://127.0.0.1:18765/alpha/v1/chat/completions",
  "region": null,
  "price_multiplier": 0.5,
  "model_prices": null
}
```

The response is HTTP 200 with the normalized `ProviderInfo`. `GET /providers?configured=true`
returns the same objects in `items`. Omitting the filter includes built-in presets.
`listProviders()` unwraps the list.

```json
{
  "items": [
    {
      "id": "alpha",
      "label": "A",
      "preset": null,
      "kind": "openai-compatible",
      "protocol": "openai-chat",
      "native": null,
      "region": null,
      "base_url": "http://127.0.0.1:18765/alpha/v1",
      "hosts": [
        "127.0.0.1"
      ],
      "enabled": true,
      "custom": true,
      "price_multiplier": 0.5,
      "model_prices": {},
      "configured": true,
      "local": false,
      "locality": "remote",
      "zero_data_retention": false,
      "zdr": false,
      "self_hosted": false,
      "self_hosted_issue": null,
      "can_self_host": true,
      "server_host": null,
      "keyless": false,
      "key_ref": "alpha",
      "key_present": true,
      "key_source": "memory",
      "ready": true,
      "problem": null,
      "base_url_verified": null,
      "data_policy": null,
      "max_concurrent": 8,
      "requests_per_minute": null
    }
  ]
}
```

The following PUT operations also return a single updated `ProviderInfo` with HTTP 200.

| Path under `/providers/alpha` | JSON body |
| --- | --- |
| `/key` | `{"api_key":"<entered key>"}` |
| `/enabled` | `{"enabled":true}` |
| `/self_hosted` | `{"self_hosted":false}` |
| `/zero_data_retention` | `{"zero_data_retention":false}` |

`GET /providers/alpha/usage?workspace=<workspace-id>` via `getProviderUsage("alpha", workspace)`
includes explicit role, fallback and panel references. Without `workspace` the project list is empty.

```json
{"app": ["writer"], "project": ["explorer"]}
```

`DELETE /providers/alpha` via `removeProvider("alpha")` returns 204 with no body. It removes
the cache and any unshared stored key. It leaves routing references for the user to reassign.

## Diagnostics

`POST /providers/alpha/test` via `testProvider("alpha")` takes `{}` or no body. A valid JSON
model list, even an empty one, is cached for configured providers. The connection deadline is
10 seconds. Redirects are disabled. The upstream status may be 200 even on failure. Check `ok`.

```json
{"model_count": 6, "status": 200, "ok": true, "code": null, "message": null, "latency_ms": 3, "provider": "alpha"}
```

If the unversioned path returns HTML, other unexpected content or 404, a successful second
probe of `/v1/models` supplies a suggestion. The user must accept the edit and test again.

```json
{"suggested_base_url": "http://127.0.0.1:18765/alpha/v1", "status": 200, "ok": false, "code": "connection.base_url_needs_version", "message": "The API address needs a version. Use http://127.0.0.1:18765/alpha/v1.", "latency_ms": 10, "provider": "alpha"}
```

An invalid model list or rejected key can also produce these responses.

```json
{"status": 200, "ok": false, "code": "connection.not_an_api", "message": "The address did not return a JSON model list. Check the API base URL.", "latency_ms": 3, "provider": "alpha"}
```

```json
{"status": 401, "ok": false, "code": "connection.auth_failed", "message": "The service rejected the API key.", "latency_ms": 2, "provider": "alpha"}
```

`status` is absent for failures without an HTTP response. `latency_ms` can then be null.
Use `errors.connection.not_an_api` or `errors.connection.base_url_needs_version`
(with `suggested_base_url`) for the new connection codes.

`testProvider("alpha", {model: "claude-sonnet-4-5"})` sends the following body to the same route.

```json
{"model": "claude-sonnet-4-5"}
```

This makes a real structured call with a 60-second deadline, up to 2,048 output tokens (reasoning
models think first) and no project tools or budget. The cost can be null. `usage_estimated` is true
when the service left token counts out and Orange counted them from the text. A refused request
carries the upstream `status`: `connection.auth_failed` (401, 403), `connection.rate_limited` (429),
`connection.no_credit` (402 or exhausted credit) or `connection.model_refused` (anything else, for
example an unknown model). A successful response and failure examples follow.
The test route returns HTTP 200 for diagnostic failures.

```json
{"provider": "alpha", "ok": true, "code": null, "message": null, "latency_ms": 210, "cost_usd": 0.00225, "usage_estimated": false}
```

```json
{"provider": "alpha", "ok": false, "code": "runtime.output_invalid", "message": "The AI model returned output in an unexpected format.", "latency_ms": 4, "cost_usd": 0.00225, "usage_estimated": false}
```

```json
{"provider": "alpha", "ok": false, "code": "connection.auth_failed", "message": "The service rejected the API key.", "latency_ms": 3, "cost_usd": null, "usage_estimated": false, "status": 401}
```

```json
{"provider": "alpha", "ok": false, "code": "connection.model_refused", "message": "The service answered HTTP 503 for this model. Check that it offers this model and that your account has credit.", "latency_ms": 3, "cost_usd": null, "usage_estimated": false, "status": 503}
```

## Discovery and prices

`GET /providers/alpha/models?refresh=true` via `getProviderModels("alpha", true)` refreshes the list.
A probe accepts up to 5 MiB and stores up to 5,000 unique printable IDs of 1–200 characters.
`refresh=false` (default) reads the cache without contacting the endpoint. `stale` is true after
24 hours. Changing the effective base URL hides the previous list. Repricing uses current config.

```json
{
  "items": [
    {
      "id": "alpha:claude-sonnet-4-5",
      "model": "claude-sonnet-4-5",
      "family": "claude",
      "type": null,
      "price": {
        "input": 1.5,
        "output": 7.5,
        "cache_read": 0.15,
        "cache_write": 1.875,
        "source": "reference"
      }
    },
    {
      "id": "alpha:foo-1",
      "model": "foo-1",
      "family": null,
      "type": null,
      "price": {
        "input": null,
        "output": null,
        "cache_read": null,
        "cache_write": null,
        "source": "unknown"
      }
    }
  ],
  "fetched_at": "2026-12-27T18:24:11.265Z",
  "stale": false
}
```

A missing, invalid or mismatched cache returns HTTP 200.

```json
{"items": [], "fetched_at": null, "stale": true}
```

A failed upstream refresh preserves the previous cache and returns HTTP 502 with the probe in
`error.details`. Provider resolution errors use their existing status and error envelope.

```json
{
  "error": {
    "code": "connection.auth_failed",
    "message": "The service rejected the API key.",
    "details": {
      "status": 401,
      "ok": false,
      "code": "connection.auth_failed",
      "message": "The service rejected the API key.",
      "latency_ms": 2,
      "provider": "alpha"
    }
  }
}
```

`GET /models?provider=alpha` includes cached IDs for configured providers without a preset, and for every
configured provider the IDs in its `model_prices`.
All rows have `price_source`. Valid sources in both routes are `user`, `catalog`, `reference`,
`local` and `unknown`. Rates are effective USD per million tokens. A null cache rate uses the input
rate. Local component rows retain `component`, `installed` and `dimensions`.

```json
{
  "items": [
    {
      "id": "alpha:claude-sonnet-4-5",
      "provider": "alpha",
      "model": "claude-sonnet-4-5",
      "name": "claude-sonnet-4-5",
      "family": "claude",
      "protocol": "openai-chat",
      "context_window": null,
      "max_output": null,
      "cost": {
        "input": 1.5,
        "output": 7.5,
        "cache_read": 0.15,
        "cache_write": 1.875
      },
      "price_source": "reference",
      "release_date": null,
      "status": null,
      "deprecated": false,
      "type": null,
      "open_weights": null,
      "capabilities": {
        "reasoning": false,
        "tool_call": false,
        "structured_output": null,
        "attachment": false,
        "temperature": true,
        "input_modalities": [
          "text"
        ],
        "output_modalities": [
          "text"
        ]
      }
    },
    {
      "id": "alpha:foo-1",
      "provider": "alpha",
      "model": "foo-1",
      "name": "foo-1",
      "family": null,
      "protocol": "openai-chat",
      "context_window": null,
      "max_output": null,
      "cost": null,
      "price_source": "unknown",
      "release_date": null,
      "status": null,
      "deprecated": false,
      "type": null,
      "open_weights": null,
      "capabilities": {
        "reasoning": false,
        "tool_call": false,
        "structured_output": null,
        "attachment": false,
        "temperature": true,
        "input_modalities": [
          "text"
        ],
        "output_modalities": [
          "text"
        ]
      }
    }
  ],
  "total": 2
}
```

## Routing and preflight

`GET /models/routing` and `PUT /models/routing` return `ProviderInfo` in `providers`.
For example, `PUT` with `{"scope":"app","roles":{"writer":"alpha:foo-1"}}` can return the
following warning. Other roles are omitted here. Pass `details` to `models.warning.price_unknown`.

```json
{
  "roles": [
    {
      "role": "writer",
      "model": "alpha:foo-1",
      "source": "app",
      "fallbacks": [],
      "fallbacks_at": {
        "app": null,
        "project": null
      },
      "fallback_source": "unset",
      "from_panel": false,
      "app": "alpha:foo-1",
      "project": null,
      "panel": null,
      "tier": "writing",
      "kind": "chat",
      "warnings": [
        {
          "code": "models.pin.unknown",
          "ref": "alpha:foo-1",
          "details": {
            "requested": "alpha:foo-1",
            "resolved": "alpha:foo-1"
          }
        },
        {
          "code": "models.warning.price_unknown",
          "ref": "alpha:foo-1",
          "details": {
            "model": "alpha:foo-1",
            "provider": "alpha",
            "command": "orange provider price alpha foo-1 --input X --output Y"
          }
        }
      ]
    }
  ],
  "providers": [
    {
      "id": "alpha",
      "label": "A",
      "preset": null,
      "kind": "openai-compatible",
      "protocol": "openai-chat",
      "native": null,
      "region": null,
      "base_url": "http://127.0.0.1:18765/alpha/v1",
      "hosts": [
        "127.0.0.1"
      ],
      "enabled": true,
      "custom": true,
      "price_multiplier": 0.5,
      "model_prices": {},
      "configured": true,
      "local": false,
      "locality": "remote",
      "zero_data_retention": false,
      "zdr": false,
      "self_hosted": false,
      "self_hosted_issue": null,
      "can_self_host": true,
      "server_host": null,
      "keyless": false,
      "key_ref": "alpha",
      "key_present": true,
      "key_source": "memory",
      "ready": true,
      "problem": null,
      "base_url_verified": null,
      "data_policy": null,
      "max_concurrent": 8,
      "requests_per_minute": null
    }
  ],
  "workspace": null,
  "demo": false
}
```

A metered chat request or a job start validating an unpriced task override returns HTTP 422.
Use `errors.budget.price_unknown` with the same details. A job already running records
`budget.price_unknown` as its failure reason.

```json
{
  "error": {
    "code": "budget.price_unknown",
    "message": "Price unknown for alpha:foo-1. Set a price in Settings → Providers or run orange provider price alpha foo-1 --input X --output Y. Use 0 for a free model.",
    "details": {
      "model": "alpha:foo-1",
      "provider": "alpha",
      "command": "orange provider price alpha foo-1 --input X --output Y"
    }
  }
}
```
