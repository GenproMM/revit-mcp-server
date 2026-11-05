# RevitMCP — групповая политика: шаги для IT

Скрипт: `gpo-prep.ps1` (в репозитории — `deploy\gpo-prep.ps1`).
Две политики: **пользователя** (при входе) и **компьютера** (при загрузке).

## 1. Положить скрипт

1. Создать папку `\\srv-dfs\BIM\06_RevitMCP\gpo\`.
2. Скопировать в неё `gpo-prep.ps1`.
3. Права на папку: чтение — `Domain Users` и `Domain Computers`; запись — только администраторы.

## 2. Политика пользователя — «RevitMCP - user»

1. gpmc.msc → создать GPO `RevitMCP - user`, привязать к OU пользователей Revit.
2. User Configuration → Policies → Windows Settings → Scripts (Logon/Logoff) → **Logon** → вкладка **Scripts** → Add:
   - Script Name: `powershell.exe`
   - Script Parameters:
     ```
     -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "\\srv-dfs\BIM\06_RevitMCP\gpo\gpo-prep.ps1"
     ```

## 3. Политика компьютера — «RevitMCP - computer»

Нужна для машин, где pyRevit установлен для всех пользователей (`C:\Program Files\pyRevit-Master`).

1. gpmc.msc → создать GPO `RevitMCP - computer`, привязать к OU компьютеров с Revit.
2. Computer Configuration → Policies → Windows Settings → Scripts (Startup/Shutdown) → **Startup** → вкладка **Scripts** → Add:
   - Script Name: `powershell.exe`
   - Script Parameters:
     ```
     -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "\\srv-dfs\BIM\06_RevitMCP\gpo\gpo-prep.ps1" -EngineOnly
     ```
3. В этой же GPO: Computer Configuration → Policies → Administrative Templates → System → Group Policy → **Configure Logon Script Delay** = Enabled, `0`.

## 4. Пробный прогон на 2–3 машинах

1. Создать группы `RevitMCP-GPO-Test-Users` и `RevitMCP-GPO-Test-Computers`, добавить 2–3 пользователя и их компьютеры.
2. В обеих GPO: Security Filtering — только эти группы; в конец Script Parameters дописать ` -DryRun`.
3. Перезагрузить тестовые машины, войти пользователями.
4. Проверить журналы (раздел 5): строки `DRY RUN would …`, нет `ERROR`.
5. Убрать ` -DryRun`, перезагрузить, проверить снова.
6. Security Filtering: заменить тестовые группы на `Authenticated Users` (для компьютерной GPO — `Domain Computers`).

## 5. Проверка на машине

```
gpresult /r
type "%ProgramData%\RevitMCP\gpo-prep.log"
type "%LOCALAPPDATA%\RevitMCP\gpo-prep.log"
"C:\Program Files\pyRevit-Master\bin\pyrevit.exe" env | findstr Engine
```

| Журнал | Значит |
|---|---|
| `-> pyrevit attach … 342 2024 …, exit 0` и `now on IPY342` | движок переключён |
| `Revit 2024 (IPY342 342) ok` | уже было в порядке |
| `left as is; RevitMCP needs Revit 2024+` | Revit 2020–2023 не трогали — норма |
| `needs an administrator: …` в журнале пользователя | ждать политику компьютера (раздел 3) |
| `routes: added host` / `host already set; kept` | Routes настроен |
| `update: ran …, exit 0` | обновление запущено |
| `stop: Revit is running` | повторится при следующем входе/загрузке |
| `STILL IronPython 2.7` или `ERROR` | передать журнал сопровождающему RevitMCP |

В выводе `pyrevit env`: у Revit 2024 и новее — `(342)`.

## 6. Ручной запуск на одной машине

Revit закрыт.

- Движок — cmd **от имени администратора**:
  ```
  powershell -NoProfile -ExecutionPolicy Bypass -File "\\srv-dfs\BIM\06_RevitMCP\gpo\gpo-prep.ps1" -EngineOnly
  ```
- Настройки и обновление — cmd **от имени пользователя**:
  ```
  powershell -NoProfile -ExecutionPolicy Bypass -File "\\srv-dfs\BIM\06_RevitMCP\gpo\gpo-prep.ps1"
  ```

С ` -DryRun` в конце — без изменений, только запись в журнал.

## 7. Откат

- Отключить: отвязать обе GPO. Сделанные изменения остаются.
- Движок обратно (администратор, Revit закрыт; клон и год — из журнала):
  ```
  "C:\Program Files\pyRevit-Master\bin\pyrevit.exe" attach <клон> 2712 <год> --allusers
  ```
  Для установки pyRevit у пользователя — без `--allusers`, от имени пользователя.
- Настройки pyRevit обратно (Revit закрыт): скопировать
  `%LOCALAPPDATA%\RevitMCP\pyRevit_config.before-gpo-<дата>.ini`
  в `%APPDATA%\pyRevit\pyRevit_config.ini`.
