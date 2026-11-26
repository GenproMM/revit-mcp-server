---
tags: [debugging, deploy, batch, cmd, installer]
date: 2026-11-26
---

# LF в .cmd — goto fail попадал не на свою метку и установка шла дальше

**Статус:** причина воспроизведена и исправлена (`.gitattributes`, CRLF-сторож в `tests/unit/test_batch_config_encoding.py`).

## Симптом

ПК a.suvorova, 2026-11-25: `install.cmd` вывел `ERROR: pyRevit's CPython engine was not found`, но не остановился, а продолжил с `[2/7] Copying the server…` и упал позже с `the server will not start under .` (пустой движок).

## Причина

`deploy/*.cmd` лежали в репозитории и в рабочей копии с LF. cmd.exe ищет метку для `goto`/`call :label`, неправильно считая смещения в LF-файле, и может продолжить выполнение не с той строки. Какая строка — зависит от размера и раскладки файла, поэтому прежний `install.cmd` работал «по везению», а после правок `goto :fail` стал попадать на шаг `[2/7]`.

Воспроизведено в песочнице: тот же сценарий без Python с LF-файлами даёт ровно экран пользователя и даже переключает `current` на новую версию без проверки импорта; с CRLF установка останавливается на первой ошибке.

## Исправление

- `.gitattributes`: `*.cmd text eol=crlf`, `*.bat text eol=crlf`; исключения `deploy/build-payload.cmd` и `deploy/config.cmd` — `eol=lf` (закреплено тестами `test_secret_pipeline.py`/`test_policy_tool.py`, файлы только сборочные, к пользователям не попадают).
- Тест: `install.cmd`, `update.cmd`, `find-python.cmd`, `publish-extension.cmd`, `rollback-extension.cmd` в рабочей копии — CRLF.
- На раздачу копировать файлы из рабочей копии (CRLF), не из `git show`/архива индекса (там LF).

См. также [[2026-11-26 — единый install.cmd вместо ручного START-HERE, CRLF у .cmd и сетевой путь вместо буквы диска]], [[cmd.exe читает config.cmd в консольной кодовой странице, не в UTF-8 файла]].
