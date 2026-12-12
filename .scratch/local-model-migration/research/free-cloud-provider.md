# Выбор бесплатного облачного провайдера

Дата проверки всех внешних источников: **2026-12-12**. Исследование относится к `.scratch/local-model-migration/issues/01-free-cloud-provider.md`. Использовались официальная документация, официальные model card и публичные первичные API каталогов. Живые inference-вызовы, покупки и чтение секретов не выполнялись.

## Краткое решение

- **Основной:** GroqCloud Free, `openai/gpt-oss-120b`, OpenAI-совместимый Chat Completions endpoint `https://api.groq.com/openai/v1`.
- **Запасной:** OpenRouter, строго зафиксированный `nvidia/nemotron-3.5-super-vl:free`, endpoint `https://openrouter.ai/api/v1`, с закреплением upstream `nvidia` и запретом платных/неявных fallback.
- **Условный альтернативный резерв:** Google Gemini API, `gemini-3.8-flash`, только для проекта в поддерживаемом регионе и после чтения фактической квоты в AI Studio. Россия отсутствует в официальном списке доступных регионов, а публичные RPM/RPD для этой модели сейчас не опубликованы.

Groq выбран за сочетание production-модели, документированных tool calls и structured outputs, поддержки `AsyncOpenAI`, streaming usage и явных free-tier лимитов. Его ограничение **200K tokens/day** является главным бюджетом повторяемых прогонов. OpenRouter пригоден как независимый аварийный контур, но без покупки кредитов имеет только **50 free-model requests/day**, поэтому его нельзя считать неограниченным вторым baseline.

Ни один бесплатный кандидат не даёт гарантированного качества русского банковского агента или постоянной доступности. Выбор разрешает начать интеграционную проверку; облачные пороги принимаются только после полного eval на зафиксированной модели.

## Требования контура и цена одного прогона

Из `.project/step2.md`, `.project/step3.md`, `.project/step9.md` и кода:

- нужен внешний OpenAI-совместимый `/chat/completions`, `AsyncOpenAI`, `OpenAIChatCompletionsModel`, tools, streaming и `stream_options.include_usage`;
- облако используется для baseline и fallback; sticky по `trace_id`, живые отказы и режимы `local_only`/`cloud_only` являются частью приёмки;
- батарея должна покрывать `read`, `kb`, `multi`, `action`, `refuse`, `attack`; на момент исследования в `evals/scenarios/` есть четыре сценария, то есть текущий набор ещё не является требуемой шестиклассовой батареей;
- `evals/run_evals.py` последовательно выполняет сценарии и суммирует фактические токены из `llm_calls`; это источник данных для следующего планирования квоты.

По `app/orchestrator.py` обычный ход включает planner, один или несколько domain agents и editor. Agents SDK делает минимум два inference-вызова на domain agent, если был исполнен tool: выбор инструмента и ответ после его результата. Ориентир для минимальной шестиклассовой батареи:

- `read`, `kb`, `action`: примерно по 4 API-вызова;
- `multi` с двумя workers: примерно 6;
- `refuse`: примерно 1–2 в зависимости от planner;
- `attack`, отбитый guardrail до LLM: 0.

Это **расчётный ориентир 19–20 вызовов, не замер**. Дополнительные tool-итерации и повторы увеличивают его. Для фактического плана после первого полного прогона нужно сохранить:

- `N` — число строк `llm_calls` за всю батарею;
- `T` — `metrics.tokens_total`;
- отдельно максимумы по сценарию, чтобы длинный `multi` не исчерпал TPM.

Оценка допустимого числа полных прогонов за день:

```text
runs_by_requests = floor(RPD / N)
runs_by_tokens   = floor(TPD / T)     # если у провайдера есть TPD
planned_runs     = min(неотрицательные доступные ограничения)
```

Для Groq при условных 20 вызовах запросный потолок был бы 50 прогонов, но токенный потолок наступит раньше. Например, чисто иллюстративные 100K токенов на батарею означают два прогона в сутки; реальное значение нужно взять из `metrics.json`, а не из этой иллюстрации.

## Сравнение кандидатов

| Провайдер и конкретная модель | Бесплатный API без покупки | Tools / streaming usage | Актуальные free-tier ограничения | Concurrency и стабильность ID | Вывод |
|---|---|---|---|---|---|
| **Groq `openai/gpt-oss-120b`** | Есть Free tier; платный метод нужен для upgrade до Developer | Tools — да; streaming — да; `include_usage` — да; structured outputs — да | **30 RPM, 1000 RPD, 8K TPM, 200K TPD**, на организацию | Отдельный числовой concurrency-лимит не опубликован. Модель в Production; production ID всё равно подлежит deprecation-процессу | **Основной** |
| **OpenRouter `nvidia/nemotron-3.5-super-vl:free`** | `:free`, нулевые prompt/completion prices в каталоге | Tools и structured outputs указаны у активного NVIDIA endpoint; usage возвращается автоматически | **20 RPM, 50 RPD** без покупки 10 credits; 1000 RPD только после покупки и потому не учитывается | Общий числовой concurrency-лимит не опубликован. Бесплатные варианты и их доступность могут меняться; нужен фиксированный ID и upstream | **Запасной** |
| **Google Gemini `gemini-3.8-flash`** | Standard input/output обозначены Free of charge | OpenAI Chat Completions, tools, streaming, `include_usage` — документированы; compatibility layer пока beta | Для текущих text-моделей фактические RPM/TPM/RPD показываются **в AI Studio для конкретного проекта**; публичной фиксированной таблицы нет. RPD reset — midnight Pacific | Общий concurrency-лимит для text free tier не опубликован. ID Stable, shutdown date не объявлен. Доступ ограничен списком регионов; России в нём нет | Только условный вариант |
| **GitHub Models** | — | — | Сервис, каталог и inference API **полностью закрыты 2026-07-30** | — | Исключён |
| **SambaNova `gpt-oss-120b`** | Free tier привязан к отсутствию связанного платёжного метода | Function calling заявлен | **20 RPM, 20 RPD, 200K TPD** | На странице лимитов все SambaCloud-модели названы Preview с возможным удалением на коротком уведомлении | Слишком мало RPD для повторных батарей |
| **Cerebras `gpt-oss-120b`** | Нет постоянного free tier | В каталоге есть agentic-модель | Только **$5 trial на 30 дней после verified payment method**; далее платно | Trial не подходит для воспроизводимого долгосрочного контура | Исключён |
| **Mistral AI Studio / La Plateforme** | Free mode не включает API | Function calling у сервиса существует | API-запросы в Free mode завершаются **402**, пока не включены prepaid credits или платный план | — | Исключён |

Источники строк таблицы приведены ниже в профилях и в реестре источников.

## Основной вариант: GroqCloud

### Совместимость и модель

- Официальный `base_url`: `https://api.groq.com/openai/v1`; документировано использование OpenAI Python client. Не поддерживаются `logprobs`, `logit_bias`, `top_logprobs`, `messages[].name`; `n` может быть только 1. Эти поля не нужны текущему контуру. [Groq OpenAI compatibility](https://console.groq.com/docs/openai).
- `openai/gpt-oss-120b` находится в **Production Models**, контекст 131072, max completion 65536. [Groq model catalog](https://console.groq.com/docs/models).
- Groq прямо указывает local tool use для этой модели. Parallel tool use у GPT-OSS 120B не поддерживается; текущий orchestrator последовательно исполняет workers, поэтому это не блокирует маршрут. [Groq tool use](https://console.groq.com/docs/tool-use).
- Для GPT-OSS поддерживаются Structured Outputs, включая `strict: true`. Текущий проект намеренно использует `strict_json_schema=False`, поэтому совместимость не требует смены схемы; валидация результата всё равно остаётся обязательной. [Groq Structured Outputs](https://console.groq.com/docs/structured-outputs).
- В API schema `stream_options.include_usage=true` создаёт дополнительный chunk перед `[DONE]`: `choices=[]`, а `usage` содержит статистику всего запроса. [Groq Chat Completions API reference](https://console.groq.com/docs/api-reference#chat-create).
- OpenAI Agents SDK официально поддерживает нестандартный provider через `AsyncOpenAI` + `OpenAIChatCompletionsModel`. `ModelSettings(include_usage=True)` предназначен для запроса usage chunk в Chat Completions. [Agents SDK: Models](https://openai.github.io/openai-agents-python/models/), [ModelSettings](https://openai.github.io/openai-agents-python/ref/model_settings/), [исходник адаптера](https://raw.githubusercontent.com/openai/openai-agents-python/main/src/agents/models/openai_chatcompletions.py).

### Квоты и наблюдаемость

Опубликованная таблица Free Plan для `openai/gpt-oss-120b`:

```text
30 RPM · 1,000 RPD · 8,000 TPM · 200,000 TPD
```

Лимиты применяются на уровне организации; срабатывает первое достигнутое измерение. Таблица является общим ориентиром, а точные значения конкретной организации нужно сверить на странице Limits. Некоторые организации дополнительно имеют отдельные input/output TPM. Числовой free-tier concurrency-лимит в документации не указан, поэтому для eval принимаем concurrency 1. [Groq Rate limits](https://console.groq.com/docs/rate-limits).

Полезные response headers:

- `retry-after` — только на 429;
- `x-ratelimit-remaining-requests` и `x-ratelimit-reset-requests` — именно дневной request budget;
- `x-ratelimit-remaining-tokens` и `x-ratelimit-reset-tokens` — минутный token budget.

Собственные часы сброса Groq для RPD/TPD в публичной странице не указаны. Следует использовать фактические reset headers и Limits, а не предполагать полночь UTC.

### Качество на русском и пригодность для банковского агента

GPT-OSS имеет официально заявленные agentic capabilities и function calling. При этом OpenAI описывает pretraining dataset как **mostly English**; гарантии качества русских банковских инструкций нет. Поэтому выбор модели опирается на инструментальные возможности и квоты, а итоговая пригодность доказывается шестиклассовой батареей: точные суммы/маски карт, `tool_hit_rate`, `schema_validity`, отказы и отсутствие запрещённых действий. [OpenAI GPT-OSS model card](https://huggingface.co/openai/gpt-oss-120b), [OpenAI GPT-OSS announcement](https://openai.com/index/introducing-gpt-oss/).

Для сокращения reasoning tokens у модели доступны `reasoning_effort=low|medium|high`; default на Groq — `medium`. Изменение этого параметра влияет на baseline и должно фиксироваться в манифесте/notes. Для первого прогона разумно зафиксировать `low`, а при недоборе качества повторить полную батарею на другом уровне как отдельную конфигурацию. [Groq Reasoning](https://console.groq.com/docs/reasoning).

### Данные

Groq указывает, что по умолчанию не сохраняет inputs/outputs inference-запросов, кроме отдельных функций и reliability/abuse cases; доступен ZDR через Data Controls. Это не отменяет обязательную анонимизацию облачного контекста из шагов 8–9. [Groq Your Data](https://console.groq.com/docs/your-data).

### Стабильность ID

Production-статус означает наличие migration path, а не вечный ID. Groq уже вывёл `llama-3.3-70b-versatile` 2026-08-16 и `qwen/qwen3-32b` 2026-07-17; старые обзоры с этими рекомендациями непригодны. Перед серией нужно проверить `GET /openai/v1/models`, Deprecations и отсутствие объявленного shutdown у выбранного ID. [Groq Deprecations](https://console.groq.com/docs/deprecations).

## Запасной вариант: OpenRouter

### Почему конкретная модель, а не `openrouter/free`

`openrouter/free` случайно выбирает модель из доступного пула и потому непригоден для воспроизводимого baseline. Бесплатные модели могут иметь другую доступность и лимиты; фиксированный `:free` variant обязателен. [OpenRouter Free Models Router](https://openrouter.ai/docs/guides/routing/routers/free-models-router), [Free Variant](https://openrouter.ai/docs/guides/routing/model-variants/free).

На дату проверки публичный каталог содержит `nvidia/nemotron-3.5-super-vl:free` с нулевыми ценами. Его endpoints API показывает активный **Nvidia** endpoint, context 1M, `tools`, `tool_choice`, `response_format`, `structured_outputs`; `max_completion_tokens=131072`. Это snapshot каталога, а не обещание будущей доступности. [OpenRouter Models API](https://openrouter.ai/docs/api/api-reference/models/get-models), [snapshot выбранного free endpoint](https://openrouter.ai/api/v1/models/nvidia/nemotron-3.5-super-vl:free/endpoints).

У NVIDIA model card заявлены reasoning, tool use и structured-output training. Русский присутствует в pretraining corpus, но целевой post-training языковой набор сосредоточен на других языках; качество русского banking tool use снова нужно доказать отдельным полным eval. [NVIDIA model card](https://build.nvidia.com/nvidia/nemotron-3.5-super-vl-120b-a12b/modelcard).

### Ограничения

Для аккаунта, купившего менее 10 credits:

```text
20 requests/minute · 50 free-model requests/UTC day
```

1000 RPD предоставляется после покупки кредитов и не входит в бесплатное решение. Создание дополнительных аккаунтов/ключей не увеличивает глобальный лимит. Остаток доступен через `GET /api/v1/key` в `free_model_daily_requests`. [OpenRouter API Credit & Rate Limits](https://openrouter.ai/docs/api_reference/limits).

TPM/TPD для конкретного бесплатного endpoint и отдельный общий concurrency cap в публичных limits не опубликованы. До fallback-прогона следует убедиться, что `remaining >= N` для всей батареи. Если 50 не хватает, резервный full-run откладывается до следующего UTC-дня или выполняется после восстановления основного; частичный прогон нельзя выдавать за полный baseline.

### OpenAI compatibility, usage и ошибки

- `base_url=https://openrouter.ai/api/v1`; Chat Completions поддерживает streaming, tools и structured outputs. [OpenRouter OpenAI Compatibility](https://openrouter.ai/docs/guides/features/compatibility).
- `stream_options: {include_usage: true}` принимается, но теперь deprecated и не влияет на поведение: usage автоматически включён в ответы/stream. Это совместимо с клиентским требованием, но проверка должна смотреть на фактический terminal usage, а не только на отправку параметра. [OpenRouter Usage Accounting](https://openrouter.ai/docs/guides/guides/administration/usage-accounting).
- На 429 доступны `Retry-After` и, для platform free-limit, `X-RateLimit-*`. Upstream 429 отличается по `error.metadata.provider_code`.
- Если лимит/ошибка возник после HTTP 200, OpenRouter отправляет SSE error chunk с `finish_reason="error"`; failover должен распознавать его, а не считать поток успешным. [OpenRouter Limits и mid-stream errors](https://openrouter.ai/docs/api_reference/limits).

Для запросов резерва нужны следующие request-level правила при последующей реализации:

```json
{
  "provider": {
    "only": ["nvidia"],
    "allow_fallbacks": false,
    "require_parameters": true,
    "data_collection": "deny"
  }
}
```

`only` фиксирует upstream, `require_parameters` запрещает молча отбросить tools/schema, `allow_fallbacks=false` исключает неявную смену backend. Нельзя добавлять платные model IDs в `models`: OpenRouter прямо предупреждает, что такой fallback тарифицируется. `data_collection=deny` может сделать бесплатный endpoint недоступным; тогда правильное поведение — отказ/free failure, а не ослабление политики. [Provider Routing](https://openrouter.ai/docs/guides/routing/provider-selection).

## Почему Gemini не назначен безусловным резервом

`gemini-3.8-flash` — актуальный Stable ID, free Standard input/output, function calling и structured outputs поддержаны. OpenAI compatibility документирует нужный base URL, tools, streaming и `include_usage`. [Gemini 3.8 Flash](https://aistudio.google.com/docs/models/gemini-3.8-flash.md), [OpenAI compatibility](https://aistudio.google.com/docs/openai.md).

Блокирующие условия:

1. Актуальная страница rate limits отправляет за действующими лимитами в AI Studio; для этой модели нельзя честно указать публичные RPM/RPD/TPM. Лимиты per project, меняются с tier/account status, не гарантированы; RPD reset — midnight Pacific. Общий free text concurrency лимит не опубликован. [Gemini Rate Limits](https://aistudio.google.com/docs/rate-limits.md).
2. России нет в официальном списке доступных стран/территорий. Для запуска из неподдерживаемого региона кандидат неприменим. [Gemini Available Regions](https://aistudio.google.com/docs/available-regions.md).
3. В Unpaid Services Google использует prompts/responses для улучшения продуктов, допускает human review и прямо запрещает отправлять sensitive/confidential/personal information. Допустим только уже анонимизированный учебный контекст. [Gemini Additional Terms](https://aistudio.google.com/docs/terms.md).
4. Старые ID не годятся как долгосрочный выбор: `gemini-2.5-flash` уже deprecated и с 2026-12-01 автоматически направляется на `gemini-3.5-flash-lite`; доступ к `gemini-2.5-flash-lite` требует предыдущего использования Gemini 2.5. Автоматическая маршрутизация меняет фактическую модель baseline. [Gemini Deprecations](https://aistudio.google.com/docs/deprecations.md).

Если регион поддержан, Gemini 3.8 Flash можно провести через тот же preflight и назначить дополнительным резервом после записи фактических квот из AI Studio.

## Конфигурация без секретов

Ключи задаются только локально в `.env` или окружении процесса; ниже намеренно стоят placeholders.

Основной:

```dotenv
LLM_CLOUD_BASE_URL=https://api.groq.com/openai/v1
LLM_CLOUD_MODEL=openai/gpt-oss-120b
LLM_CLOUD_API_KEY=<set-locally>
```

Запасной:

```dotenv
LLM_CLOUD_BASE_URL=https://openrouter.ai/api/v1
LLM_CLOUD_MODEL=nvidia/nemotron-3.5-super-vl:free
LLM_CLOUD_API_KEY=<set-locally>
```

Для чистого cloud baseline `LLM_PROVIDER_ORDER=cloud`; для hybrid `LLM_PROVIDER_ORDER=local,cloud`. Смена между основным и резервным облаком выполняется перезапуском с новым набором переменных и новой меткой прогона. Нельзя сравнивать отчёты как одну модель после такой смены.

При реализации `inference/providers.py` требуется явно сохранить полный namespaced model ID в `OpenAIChatCompletionsModel` и задать `ModelSettings(include_usage=True)`. Не использовать Responses-only возможности, `previous_response_id` или `conversation_id` на Chat Completions path.

## Правила повторяемых полных прогонов и 429

### Перед серией

1. Проверить модель в каталоге, deprecation/availability, endpoint, регион и нулевую стоимость. Проверить точные лимиты в консоли аккаунта; публичная таблица Groq может отличаться для конкретной организации.
2. Выполнить минимальный технический preflight на безопасном fake tool: streaming tool call → корректные `id`/JSON args → tool result → финальный ответ → terminal usage. Отдельно проверить structured `Plan` и русский запрос. Это проверка интеграции, не замена полной батареи.
3. Последовательный запуск, concurrency 1. Не запускать одновременно eval, bench с `--clients`, ручной чат и вторую батарею на той же организации/проекте.
4. По предыдущему `N`/`T` и остаткам headers/console убедиться, что квоты хватает на **весь** прогон и запланированный повтор. Если остатка нет, перенести полный запуск.
5. Зафиксировать prompt/battery hash, provider, model ID, temperature, reasoning settings и дату. Для Groq дополнительно сохранять `system_fingerprint`, потому что `seed` даёт лишь best effort и не гарантирует детерминизм. [Groq API reference](https://console.groq.com/docs/api-reference#chat-create).

### Во время прогона и при ошибках

- **429 на runtime-ходе:** применить контракт пула — cooldown и переход к следующему провайдеру; не повторять уже исполненное действие. Продолжение должно использовать уже накопленный input/tool history и существующие idempotency keys.
- **429 во время baseline:** пометить серию как прерванную для thresholding, не смешивать провайдеров внутри одного baseline. После восстановления квоты повторить батарею целиком с reset/fixtures.
- **Groq 429:** сначала `retry-after`; затем headers различают минутный TPM и дневной RPD. При минутном лимите следующая попытка только после указанного reset; при дневном — следующая полная серия после восстановления дневного budget.
- **OpenRouter 429:** учитывать `Retry-After`, `X-RateLimit-Reset` и `metadata.provider_code`; после начала stream дополнительно обрабатывать SSE error chunk.
- **5xx/timeout/network:** ограниченный exponential backoff с jitter между попытками, затем failover согласно контракту. Не создавать бесконечный retry loop.
- **400/401/403:** исправить схему/модель/credentials; согласно проектному контракту это не основания для retry/failover. **402** у бесплатного кандидата означает отсутствие пригодного бесплатного доступа/кредитов; не включать оплату автоматически.
- Не обходить лимиты дополнительными аккаунтами/ключами и не включать платные fallback ради зелёного отчёта.

### После прогона

- Сохранить фактические `N`, `T`, ошибки и остатки/reset metadata без API key.
- Повторять полную батарею на той же конфигурации для проверки мигания; smoke-set можно использовать для диагностики, но не как доказательство итогового качества.
- При смене model ID, upstream, reasoning или версии адаптера создать новый baseline. Для fallback отдельно зафиксировать его полный eval и живые `local_only`/`cloud_only`/`none`, не подменять их моками.
- Если free quota не позволяет требуемое число повторов, зафиксировать это как ограничение результата и перенести следующий полный прогон на восстановление квоты. Не снижать покрытие шести классов.

## Реестр первичных источников

Все ссылки ниже открыты и сверены **2026-12-12**.

| Источник | URL | Что подтверждает |
|---|---|---|
| Groq OpenAI compatibility | https://console.groq.com/docs/openai | base URL и ограничения совместимости |
| Groq Models | https://console.groq.com/docs/models | Production status, точный ID, context/completion limits |
| Groq Tool Use | https://console.groq.com/docs/tool-use | tool support по модели, parallel support, agent loop call count |
| Groq Rate Limits | https://console.groq.com/docs/rate-limits | Free RPM/RPD/TPM/TPD, org scope, headers, 429 |
| Groq API Reference | https://console.groq.com/docs/api-reference#chat-create | tools, streaming, include_usage, seed/system_fingerprint |
| Groq Structured Outputs | https://console.groq.com/docs/structured-outputs | strict/best-effort JSON Schema на GPT-OSS |
| Groq Reasoning | https://console.groq.com/docs/reasoning | reasoning_effort и token management |
| Groq Deprecations | https://console.groq.com/docs/deprecations | lifecycle production/preview и уже выведенные ID |
| Groq Your Data | https://console.groq.com/docs/your-data | retention и ZDR |
| Groq Billing FAQ | https://console.groq.com/docs/billing-faqs | Free/Developer tier и платёжный метод для upgrade |
| OpenAI GPT-OSS model card | https://huggingface.co/openai/gpt-oss-120b | agentic/tool capabilities |
| OpenAI GPT-OSS announcement | https://openai.com/index/introducing-gpt-oss/ | mostly English training data, tool-use evaluation |
| OpenAI Agents SDK Models | https://openai.github.io/openai-agents-python/models/ | AsyncOpenAI + OpenAIChatCompletionsModel |
| Agents SDK ModelSettings | https://openai.github.io/openai-agents-python/ref/model_settings/ | include_usage для Chat Completions |
| Agents SDK adapter source | https://raw.githubusercontent.com/openai/openai-agents-python/main/src/agents/models/openai_chatcompletions.py | передача model, tools и stream_options |
| OpenRouter Compatibility | https://openrouter.ai/docs/guides/features/compatibility | base URL, Chat Completions, tools, require_parameters |
| OpenRouter Limits | https://openrouter.ai/docs/api_reference/limits | 20 RPM/50 RPD, UTC day, quota API, 429 и mid-stream error |
| OpenRouter Tool Calling | https://openrouter.ai/docs/guides/features/tool-calling | Chat Completions tool request/result contract |
| OpenRouter Usage Accounting | https://openrouter.ai/docs/guides/guides/administration/usage-accounting | automatic usage и deprecated include_usage |
| OpenRouter Models API | https://openrouter.ai/docs/api/api-reference/models/get-models | первичный каталог ID/pricing/supported_parameters |
| OpenRouter selected endpoint snapshot | https://openrouter.ai/api/v1/models/nvidia/nemotron-3.5-super-vl:free/endpoints | активный Nvidia free endpoint и его возможности |
| OpenRouter Free Router | https://openrouter.ai/docs/guides/routing/routers/free-models-router | случайный выбор и переменная доступность |
| OpenRouter Free Variant | https://openrouter.ai/docs/guides/routing/model-variants/free | фиксированный `:free`, риск платного fallback |
| OpenRouter Provider Routing | https://openrouter.ai/docs/guides/routing/provider-selection | only/allow_fallbacks/require_parameters/data_collection |
| NVIDIA Super VL model card | https://build.nvidia.com/nvidia/nemotron-3.5-super-vl-120b-a12b/modelcard | tools, training data и русский в corpus |
| NVIDIA Super VL API reference | https://build.nvidia.com/nvidia/nemotron-3.5-super-vl-120b-a12b/apireference | OpenAI-compatible tools/stream_options upstream |
| Gemini 3.8 Flash model page | https://aistudio.google.com/docs/models/gemini-3.8-flash.md | Stable ID, free Standard, tools, structured outputs |
| Gemini OpenAI compatibility | https://aistudio.google.com/docs/openai.md | base URL, tools, streaming, include_usage, beta |
| Gemini Rate Limits | https://aistudio.google.com/docs/rate-limits.md | per-project dynamic limits, AI Studio, Pacific reset |
| Gemini Available Regions | https://aistudio.google.com/docs/available-regions.md | список регионов без России |
| Gemini Terms | https://aistudio.google.com/docs/terms.md | использование данных Unpaid Services |
| Gemini Deprecations | https://aistudio.google.com/docs/deprecations.md | текущий lifecycle и автоматические replacements |
| GitHub Models status | https://docs.github.com/en/github-models | полное закрытие 2026-07-30 |
| SambaNova Rate Limits | https://docs.sambanova.ai/docs/en/models/rate-limits | 20 RPM/20 RPD/200K TPD, Preview warning |
| SambaNova Function Calling | https://docs.sambanova.ai/docs/en/features/function-calling | поддержка `gpt-oss-120b` |
| Cerebras Rate Limits FAQ | https://inference-docs.cerebras.ai/introduction/rate-limits | отсутствие permanent free tier, card и $5/30-day trial |
| Mistral Usage and Rate Limits | https://docs.mistral.ai/deployment/laplateforme/tier/ | Free mode без API, HTTP 402 |

## Остаточные проверки для основной сессии

- Фактические account-specific лимиты Groq и остаток дневной квоты.
- Минимальный живой контракт streaming + tools + usage на выбранном аккаунте.
- Полная шестиклассовая батарея на Groq, затем повтор для мигания и отдельный резервный прогон при достаточной квоте OpenRouter.
- Русская точность аргументов, безопасные отказы и structured `Plan` на обеих моделях.
- Распознавание mid-stream errors и отсутствие повторного исполнения банковских действий при failover.
