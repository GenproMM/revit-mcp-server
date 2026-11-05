# RevitMCP — групповая политика: шаги для IT

Скрипт: `\\srv-dfs\BIM\06_RevitMCP\gpo\gpo-prep.ps1` (уже на месте, доступ настроен).

Одна GPO `RevitMCP` с двумя записями:
- **при входе пользователя** — движок pyRevit пользователя, настройка Routes, обновление RevitMCP;
- **при загрузке компьютера** — движок pyRevit, установленного для всех пользователей.

Знать, на каких машинах pyRevit установлен для всех пользователей, не нужно: скрипт определяет это сам и на остальных машинах ничего не меняет.

## 1. Пробный запуск вручную на одной машине

Revit закрыт.

1. cmd **от имени администратора**:
   ```
   powershell -NoProfile -ExecutionPolicy Bypass -File "\\srv-dfs\BIM\06_RevitMCP\gpo\gpo-prep.ps1" -EngineOnly -DryRun
   type "%ProgramData%\RevitMCP\gpo-prep.log"
   ```
2. cmd **от имени пользователя** (обычное окно):
   ```
   powershell -NoProfile -ExecutionPolicy Bypass -File "\\srv-dfs\BIM\06_RevitMCP\gpo\gpo-prep.ps1" -DryRun
   type "%LOCALAPPDATA%\RevitMCP\gpo-prep.log"
   ```
3. В журналах строки `DRY RUN would …` и нет `ERROR` — выполнить те же две команды **без** ` -DryRun`.
4. Проверить результат по разделу 5.

## 2. Создать политику для тестовой группы

1. Создать группу `RevitMCP-GPO-Test`, добавить в неё 2–3 пользователей Revit и их компьютеры.
2. gpmc.msc → создать GPO `RevitMCP`. Привязать её к OU пользователей Revit **и** к OU их компьютеров (или к общему родительскому OU).
3. GPO `RevitMCP` → Edit → **User Configuration → Policies → Windows Settings → Scripts (Logon/Logoff) → Logon** → вкладка **Scripts** → Add:
   - Script Name: `powershell.exe`
   - Script Parameters:
     ```
     -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "\\srv-dfs\BIM\06_RevitMCP\gpo\gpo-prep.ps1" -DryRun
     ```
4. **Computer Configuration → Policies → Windows Settings → Scripts (Startup/Shutdown) → Startup** → вкладка **Scripts** → Add:
   - Script Name: `powershell.exe`
   - Script Parameters:
     ```
     -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "\\srv-dfs\BIM\06_RevitMCP\gpo\gpo-prep.ps1" -EngineOnly -DryRun
     ```
5. **Computer Configuration → Policies → Administrative Templates → System → Group Policy → Configure Logon Script Delay** = Enabled, `0`.
6. GPO `RevitMCP` → вкладка **Scope** → Security Filtering: удалить `Authenticated Users`, добавить `RevitMCP-GPO-Test`. Вкладка **Delegation**: `Domain Computers` — Read.

## 3. Пробный прогон через политику

1. Перезагрузить тестовые компьютеры, войти тестовыми пользователями.
2. Проверить журналы (раздел 5): строки `DRY RUN would …`, нет `ERROR`.
3. Убрать пробный режим. gpmc.msc → GPO `RevitMCP` → Edit:
   - User Configuration → Policies → Windows Settings → Scripts (Logon/Logoff) → **Logon** → вкладка Scripts → выделить `powershell.exe` → **Edit** → в поле Script Parameters стереть ` -DryRun` в конце → OK → OK;
   - Computer Configuration → Policies → Windows Settings → Scripts (Startup/Shutdown) → **Startup** → вкладка Scripts → выделить `powershell.exe` → **Edit** → в поле Script Parameters стереть ` -DryRun` в конце → OK → OK.
4. Перезагрузить тестовые компьютеры, войти, проверить журналы снова (раздел 5).

## 4. Включить для всех

GPO `RevitMCP` → Scope → Security Filtering: удалить `RevitMCP-GPO-Test`, добавить `Authenticated Users`.

## 5. Проверка на машине

Может выполнить сам пользователь, права администратора не нужны. Обычное окно cmd:

```
gpresult /r
type "%ProgramData%\RevitMCP\gpo-prep.log"
type "%LOCALAPPDATA%\RevitMCP\gpo-prep.log"
```

- `gpresult /r`: в разделах компьютера и пользователя есть `RevitMCP`.
- Журнал `%ProgramData%` есть только на машинах с pyRevit для всех пользователей; его отсутствие на остальных — норма.

| Строка журнала | Значит |
|---|---|
| `-> pyrevit attach … 342 2024 …, exit 0` и `now on IPY342` | движок переключён |
| `Revit 2024 (IPY342 342) ok` | уже было в порядке |
| `left as is; RevitMCP needs Revit 2024+` | Revit 2020–2023 не трогали — норма |
| `needs an administrator: …` в журнале `%LOCALAPPDATA%` | сделает запись при загрузке компьютера; после перезагрузки должно стать `ok` |
| `routes: added host` / `host already set; kept` | Routes настроен |
| `update: ran …, exit 0` | обновление запущено |
| `stop: Revit is running` | повторится при следующем входе или загрузке |
| `pyrevit.exe not found; skipped` в журнале `%ProgramData%` | pyRevit установлен у пользователя, движок переключает запись при входе — норма |
| `STILL IronPython 2.7`, `exit` не 0, `ERROR` | передать оба журнала сопровождающему RevitMCP |

## 6. Откат

- **Отключить политику:** отвязать GPO `RevitMCP` от OU. Уже сделанные изменения остаются.
- **Вернуть движок.** В журнале есть строка с выполненной командой, например:
  ```
  engine: Revit 2024 (DEFAULT 2712, AllUsers) -> pyrevit attach Unnamed-363FBF8 342 2024 --allusers, exit 0
  ```
  Откат — та же команда с `2712` вместо `342`, при закрытом Revit:
  - строка из журнала `%ProgramData%` (есть `--allusers`) — cmd от имени администратора:
    ```
    "C:\Program Files\pyRevit-Master\bin\pyrevit.exe" attach Unnamed-363FBF8 2712 2024 --allusers
    ```
  - строка из журнала `%LOCALAPPDATA%` (без `--allusers`) — cmd от имени пользователя:
    ```
    "%APPDATA%\pyRevit-Master\bin\pyrevit.exe" attach master 2712 2024
    ```
  Имя после `attach` (`Unnamed-363FBF8`, `master`) и год — копировать из своей строки журнала, они на разных машинах разные.
- **Вернуть настройки pyRevit** (Revit закрыт): скопировать `%LOCALAPPDATA%\RevitMCP\pyRevit_config.before-gpo-<дата>.ini` в `%APPDATA%\pyRevit\pyRevit_config.ini`.
