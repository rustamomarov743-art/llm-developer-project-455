# Выбор бесплатного облачного провайдера

Type: research
Status: resolved
Labels: wayfinder:research

## Question

Какой внешний бесплатный OpenAI-совместимый API с tool calls использовать для облачного baseline и fallback, какие ограничения free tier влияют на повторяемые eval-прогоны и какой провайдер остаётся запасным?

## Answer

Проверка официальных источников выполнена 2026-12-12. Полное сравнение кандидатов, ссылки и правила запуска сохранены в [отчёте исследования](../research/free-cloud-provider.md).

### Основной провайдер

Для облачного baseline и основного fallback выбран **GroqCloud Free** с production-моделью `openai/gpt-oss-120b`:

```dotenv
LLM_CLOUD_BASE_URL=https://api.groq.com/openai/v1
LLM_CLOUD_MODEL=openai/gpt-oss-120b
LLM_CLOUD_API_KEY=<set-locally>
```

Официально подтверждены OpenAI-совместимый Chat Completions API, tool calls, streaming и `stream_options.include_usage`. Опубликованные лимиты Free Plan на организацию: **30 RPM, 1000 RPD, 8000 TPM и 200000 TPD**. Перед серией фактические значения сверяются на странице Limits конкретной организации. Отдельный числовой лимит concurrency не опубликован, поэтому eval выполняется последовательно.

Источники: [Groq Models](https://console.groq.com/docs/models), [OpenAI compatibility](https://console.groq.com/docs/openai), [Tool Use](https://console.groq.com/docs/tool-use), [Rate Limits](https://console.groq.com/docs/rate-limits).

### Запасной провайдер

Запасным выбран **OpenRouter** с фиксированной бесплатной моделью `nvidia/nemotron-3.5-super-vl:free`:

```dotenv
LLM_CLOUD_BASE_URL=https://openrouter.ai/api/v1
LLM_CLOUD_MODEL=nvidia/nemotron-3.5-super-vl:free
LLM_CLOUD_API_KEY=<set-locally>
```

На дату проверки активный upstream `nvidia` имеет нулевые prompt/completion prices и поддерживает tools, `tool_choice`, structured outputs. Для аккаунта без покупки 10 credits действуют **20 RPM и 50 запросов к free-моделям в UTC-сутки**. Остаток проверяется через `GET /api/v1/key` до полного прогона. Случайный router `openrouter/free` не используется. При последующей реализации резервный вызов закрепляется за `provider.only=["nvidia"]`, с `allow_fallbacks=false` и `require_parameters=true`; платные model fallback не добавляются. Доступность бесплатной модели и upstream проверяется перед каждой серией.

Источники: [OpenRouter Limits](https://openrouter.ai/docs/api_reference/limits), [snapshot выбранного endpoint](https://openrouter.ai/api/v1/models/nvidia/nemotron-3.5-super-vl:free/endpoints), [Provider Routing](https://openrouter.ai/docs/guides/routing/provider-selection).

### Повторяемые прогоны

- Каждый baseline выполняется на одном зафиксированном provider/model/upstream и с неизменными inference-параметрами; смена любого из них требует отдельного baseline.
- Перед запуском проверяются доступность модели, квоты аккаунта и минимальный живой контракт streaming → tool call → tool result → финальный ответ → terminal usage. Ключи в артефакты не записываются.
- Прогоны не выполняются параллельно с bench или ручным чатом на той же квоте. После первого полного запуска фиксируются фактические `N` (число строк `llm_calls`) и `T` (`metrics.tokens_total`); по ним и остаткам квоты планируются повторы.
- При `429` учитываются `Retry-After` и reset headers. Прерванный baseline помечается непригодным для порогов и после восстановления квоты повторяется целиком; провайдеры внутри одного baseline не смешиваются.
- При runtime-отказе действует контракт пула и деградации: допустим переход к следующему провайдеру без повторного исполнения банковских действий. Для OpenRouter дополнительно распознаётся SSE error после HTTP 200.
- Качество русского банковского tool use заранее не предполагается: оно доказывается полной шестиклассовой eval-батареей. Дневной TPD Groq и 50 RPD OpenRouter ограничивают число повторов, но не сокращают обязательное покрытие.

GitHub Models исключён из-за закрытия сервиса 2026-07-30; Mistral Free не включает API, Cerebras предлагает только ограниченный trial после привязки платёжного метода, SambaNova даёт лишь 20 RPD. Gemini остаётся условной альтернативой только в поддерживаемом регионе и после проверки персональных квот AI Studio.
