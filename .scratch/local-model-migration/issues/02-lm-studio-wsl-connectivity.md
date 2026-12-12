# Подключение LM Studio из Windows

Type: task
Status: resolved
Labels: wayfinder:task

## Question

Подтвердить транспорт между контуром и LM Studio в Windows: запустить сервер, загрузить `qwen2.5-7b-instruct`, получить `GET /v1/models`, зафиксировать рабочий `LLM_LOCAL_BASE_URL`, точное имя модели и абсолютный путь к GGUF для последующей проверки SHA-256.

## Answer

Весь контур и LM Studio работают в Windows; WSL2 для транспорта не используется. Выполнены команды:

```bash
lms server start --bind 127.0.0.1
lms load qwen2.5-7b-instruct --context-length 8192 --yes
curl --fail http://127.0.0.1:1234/v1/models
```

`GET /v1/models` успешно вернул `qwen2.5-7b-instruct`; `lms ps` подтверждает загруженную модель с контекстом 8192. Для контура:

```text
LLM_LOCAL_BASE_URL=http://127.0.0.1:1234/v1
LLM_LOCAL_MODEL=qwen2.5-7b-instruct
```

Абсолютный путь к модели: `G:\lm studio models\lmstudio-community\Qwen2.5-7B-Instruct-GGUF\Qwen2.5-7B-Instruct-Q4_K_M.gguf`.

Размер файла: 4 683 073 952 байта. Фактический SHA-256: `3E357AB3EDA2C442F25C0080BB8998EEDC05FD16CE1728EACFF9CCC5C3D240C6`.
