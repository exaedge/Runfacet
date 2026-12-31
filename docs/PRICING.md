# API-equivalent pricing provenance

On Mac, check for Codex and Claude Code rates together. Automatic checks on GitHub are off by default and run every 24 hours when enabled. Review the verified signed catalog before applying it manually. You can restore the previous catalog. Estimates use API rates and do not represent subscription charges.

- Catalog review date: 2026-12-13
- Profile version: `2026-12-13-standard`
- Catalog adoption / effective date: 2026-12-13 (provenance, not model release date)
- Currency: USD
- Unit: USD per 1,000,000 text tokens
- Pricing class: Standard short-context API rates (30-minute cache write)

| Model | Input | Cached input | Cache write | Output | Source |
|---|---:|---:|---:|---:|---|
| `gpt-6.3-astra` | 8.00 | 0.40 | 10.00 | 40.00 | [OpenAI model page](https://developers.openai.com/api/docs/models/gpt-6.3-astra) |
| `gpt-6.2-sol` | 2.00 | 0.10 | 2.50 | 10.00 | [OpenAI model page](https://developers.openai.com/api/docs/models/gpt-6.2-sol) |
| `gpt-6.2-astra` | 8.00 | 0.40 | 10.00 | 40.00 | [OpenAI model page](https://developers.openai.com/api/docs/models/gpt-6.2-astra) |
| `gpt-6-astra` | 10.00 | 1.00 | 12.50 | 50.00 | [OpenAI model page](https://developers.openai.com/api/docs/models/gpt-6-astra) |
| `gpt-6.1-sol` | 2.00 | 0.10 | 2.50 | 10.00 | [OpenAI model page](https://developers.openai.com/api/docs/models/gpt-6.1-sol) |
| `gpt-6.1-terra` | 1.00 | 0.05 | 1.25 | 5.00 | [OpenAI Standard pricing](https://developers.openai.com/api/docs/pricing) |
| `gpt-6-sol` | 2.00 | 0.20 | 2.50 | 10.00 | [OpenAI model comparison](https://developers.openai.com/api/docs/models/compare?model=gpt-6-sol) |
| `gpt-6-luna` | 0.10 | 0.01 | 0.125 | 0.50 | [OpenAI model page](https://developers.openai.com/api/docs/models/gpt-6-luna) |
| `gpt-5.6-sol` / `gpt-5.6` | 5.00 | 0.50 | 6.25 | 30.00 | [OpenAI model page](https://developers.openai.com/api/docs/models/gpt-5.6-sol) |
| `gpt-5.6-terra` | 2.00 | 0.20 | 2.50 | 12.00 | [OpenAI model comparison](https://developers.openai.com/api/docs/models/compare) |
| `gpt-5.6-luna` | 0.20 | 0.02 | 0.25 | 1.20 | [OpenAI model page](https://developers.openai.com/api/docs/models/gpt-5.6-luna) |

Cache-write rates use the published rule of 1.25 times uncached input where the model comparison does not present a separate table value. Runfacet uses the rates in the active profile. The bundled estimate does not adjust individual requests for long-context thresholds, 12-hour cache writes, or Batch, Flex, Fast, Priority, and other service tiers.

Reasoning tokens are included in output tokens. Input is divided into ordinary, cached and cache-write input; the corresponding rate is applied to each category.

Unknown models are excluded from estimated costs.

The aggregate estimated cost is therefore a partial sum whenever priced coverage is below 100%. The dashboard identifies the estimate as covering only priced models. Unknown rates are excluded from the total.

## Local user-managed profiles

The Web dashboard supports a local JSON pricing profile. You can change model rates or reset them to the bundled catalog. The active profile applies to the entire selected period, including earlier usage. Invalid profiles do not replace a valid current profile. Profile changes and cost calculations stay on your computer.
