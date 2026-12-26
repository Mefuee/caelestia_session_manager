# План улучшений hyprland_session_manager

Ветка: `session-manager-improvements` (отвечается от `full-session-restore`).
Каждый пункт — отдельный коммит с тестами. Проверка после каждого пункта:
`python3 -m unittest discover -s tests -v` · `shellcheck install.sh uninstall.sh tests/smoke.sh` ·
`python3 -m json.tool config.example.json` · `tests/smoke.sh`.
На живой машине разрешено только `save`/`status`; `restore` не запускать без явного согласия.

## Фаза 1 — быстрые победы
- [x] 0a. Закоммитить стаждённое изменение `.gitignore` (игнор `TODO.txt`)
- [x] 0b. Создать `PLAN.md`
- [x] 1a. Убрать хардкод `"terminal_shell": "fish"` из `config.example.json` (закрывает TODO #1);
      тест: пример конфига — валидный JSON, все ключи известны, `terminal_shell` не переопределён
- [x] 1b. Fail-fast вне Hyprland: `main(argv)` + проверка `HYPRLAND_INSTANCE_SIGNATURE` (код 1,
      понятное сообщение); тесты main()
- [x] 1c. Строгий разбор в `dispatch()`: returncode + префикс `error` вместо `"error" in out.lower()`;
      тесты с мок-`subprocess.run` (успех `ok`/rc=0, ошибка `error: ...`/rc=7 — проверено на 0.57.2)
- [x] 1d. `build_cmd()`: try/except вокруг `TERMINALS[cls].format(...)` → дефолтный шаблон + warning
      вместо `KeyError`; тесты
- [x] 1e. Лог через stdlib `logging` + `RotatingFileHandler` (даты в записях) вместо ручного
      `trim_log()`; тесты записи и ротации

## Фаза 2 — bare Hyprland first-class
- [x] 2a. `install.sh --hyprland-hook`: идемпотентная дописывающая строка `dofile(...)` в
      `~/.config/hypr/hyprland.lua` под маркером (тот же паттерн, что у caelestia-хука);
      `uninstall.sh` симметрично вырезает эти две строки (файл удаляется, если его
      создал установщик и другого контента нет)
- [x] 2b. Новый `systemd/hyprland-session-restore.service` (`WantedBy=graphical-session.target`):
      `import-environment` + `restore`. Устанавливается, но НЕ включается (вместе с lua-хуком
      дал бы двойной restore); ExecStart сам выводит `HYPRLAND_INSTANCE_SIGNATURE` из сокета в
      `$XDG_RUNTIME_DIR/hypr/` (в user-менеджере его нет), потом `import-environment` (чтобы
      таймер дотянулся до Hyprland) и `restore` (сам ждёт Hyprland через `wait_for_hyprland`).
      install.sh/uninstall.sh/smoke.sh/README обновлены
- [x] 2c. Раздел README «bare Hyprland» (`--hyprland-hook` как основной путь,
      ручной рецепт — для прочих сетапов); шаг 5b, опции и «Uninstallation»
- [x] 2d. Обновить `tests/smoke.sh` под новый флаг (в коммите 2a: дефолтная установка не
      трогает `hyprland.lua`, повторный запуск без дублей, чистое удаление при uninstall)

## Фаза 3 — формат session.json v2
- [x] 3a. `{"version": 2, "saved_at": <epoch>, "windows": [...]}` с обратной совместимостью v1;
      логировать возраст снимка при restore; тесты v1/v2

## Фаза 4 — скорость восстановления
- [x] 4a. Ленивый `.desktop`-индекс с дисковым кэшем в `CACHE_DIR` (инвалидация по TTL/mtime):
      `desktop-index.json` (`{built_at, dirs, index}`), отпечаток — `{каталог: {файл: mtime}}`;
      кэш валиден, если возраст < `DESKTOP_INDEX_TTL` (24 ч) и отпечаток каталогов совпал;
      запись атомарная (tmp + `os.replace`), ошибки записи игнорируются; `save_session`
      использует `get_desktop_index()`; тесты `DesktopIndexCacheTests`
- [x] 4b. Параллельный запуск окон с общим дедлайном ожидания (флаг `parallel_launch`,
      включён по умолчанию): все `exec_cmd` отправляются пачкой (`dispatch_launch`),
      окна ожидаются одним poll-циклом `wait_for_launches` с общим `RESTORE_TIMEOUT`
      на пачку; раскладка выполняется после появления окон строго в порядке плана,
      чтобы якоря/preselect dwindle не ломались; при выключенном флаге — прежний
      последовательный сценарий; хелпер `as_bool` для булевых флагов конфига; тесты
- [x] 4c. Poll-по-состоянию в `verify_placement` вместо фиксированных sleep; константы таймига
      (`e38bf48`)
- [x] 4d. Кэш снимка `clients` между проходами сходимости раскладки, один снимок на
      `apply_layout_ratios` (`9cc70f1`)
- [x] 4e. Убрать фиксированный `time.sleep(STARTUP_DELAY)` в начале restore: ждать готовности
      Hyprland poll-ом (`monitors` непустой) с дедлайном; тесты
- [x] 4f. Снимок `clients` переиспользуется между `correct_internal_ratios` и
      `converge_tiled_sizes` в `apply_layout_ratios` (`correct_internal_ratios`
      возвращает использованный снимок); poll-циклы (`verify_placement`,
      `launch_and_wait`, `settle_and_recover`) намеренно опрашивают заново —
      им нужны свежие данные; тесты

## Фаза 5 — добор
- [x] 5a. CLI-команда `status` — read-only диагностика: путь/mtime/размер
      session.json, версия из meta, число окон, разбивка по классам и
      воркспейсам, доступность Hyprland (signature → `get_monitors()`).
      Работает без `HYPRLAND_INSTANCE_SIGNATURE` (проверка env в `main()`
      обходится для `status`). Тесты: `StatusTests` (5 шт.), всего 71.
      README: Manual usage + Troubleshooting.
- [x] 5b. Сохранение/восстановление групп окон (поле `grouped` из `clients -j`)
      — `group_of()` читает `grouped`, `save_session` пишет его в entry;
      `collect_groups()` дедуплицирует, `restore_groups()` пересоздаёт группу
      через `hl.dsp.group.toggle` + `window.group:add` (eval) с retry и settle.
      Тесты: `GroupTests` (6 шт.), всего 77. Проверено на живой сессии.
- [x] 5c. Тесты для `bind_saved_monitors`, `refresh_special_workspaces`, `settle_and_recover`,
      ветки сохранения терминала: `MonitorBindingTests` (4), `SpecialWorkspaceTests` (4),
      `SettleRecoverTests` (3, с моками `time.monotonic`/`get_clients`),
      `TerminalSaveTests` (2). Всего 90 тестов.
- [ ] 5d. (roadmap) Масштабирование геометрии под текущее разрешение мониторов
      (`clients -j` отдаёт `monitor` индексом, `monitors -j` — id+name)