# План улучшений hyprland_session_manager

Ветка: `session-manager-improvements` (отвечается от `full-session-restore`).
Каждый пункт — отдельный коммит с тестами. Проверка после каждого пункта:
`python3 -m unittest discover -s tests -v` · `shellcheck install.sh uninstall.sh tests/smoke.sh` ·
`python3 -m json.tool config.example.json` · `tests/smoke.sh`.
На живой машине разрешено только `save`/`status`; `restore` не запускать без явного согласия.

## Фаза 1 — быстрые победы
- [x] 0a. Закоммитить стаждённое изменение `.gitignore` (игнор `TODO.txt`)
- [x] 0b. Создать `PLAN.md`
- [ ] 1a. Убрать хардкод `"terminal_shell": "fish"` из `config.example.json` (закрывает TODO #1);
      тест: пример конфига — валидный JSON, все ключи известны, `terminal_shell` не переопределён
- [ ] 1b. Fail-fast вне Hyprland: `main(argv)` + проверка `HYPRLAND_INSTANCE_SIGNATURE` (код 1,
      понятное сообщение); тесты main()
- [ ] 1c. Строгий разбор в `dispatch()`: returncode + префикс `error` вместо `"error" in out.lower()`;
      тесты с мок-`subprocess.run` (успех `ok`/rc=0, ошибка `error: ...`/rc=7 — проверено на 0.57.2)
- [ ] 1d. `build_cmd()`: try/except вокруг `TERMINALS[cls].format(...)` → дефолтный шаблон + warning
      вместо `KeyError`; тесты
- [ ] 1e. Лог через stdlib `logging` + `RotatingFileHandler` (даты в записях) вместо ручного
      `trim_log()`; тесты записи и ротации

## Фаза 2 — bare Hyprland first-class
- [ ] 2a. `install.sh --hyprland-hook`: идемпотентная дописывающая строка `dofile(...)` в
      `~/.config/hypr/hyprland.lua` под маркером (тот же паттерн, что у caelestia-хука)
- [ ] 2b. Новый `systemd/hyprland-session-restore.service` (`WantedBy=graphical-session.target`):
      `import-environment` + `restore`
- [ ] 2c. Раздел README «bare Hyprland» с рецептом `exec-once`
- [ ] 2d. Обновить `tests/smoke.sh` под новый флаг

## Фаза 3 — формат session.json v2
- [ ] 3a. `{"version": 2, "saved_at": <epoch>, "windows": [...]}` с обратной совместимостью v1;
      логировать возраст снимка при restore; тесты v1/v2

## Фаза 4 — скорость восстановления
- [ ] 4a. Ленивый `.desktop`-индекс с дисковым кэшем в `CACHE_DIR` (инвалидация по TTL/mtime)
- [ ] 4b. Параллельный запуск окон с общим дедлайном ожидания (флаг конфига; поведение по
      умолчанию — уточнить с пользователем: включать сразу или выключено)

## Фаза 5 — добор
- [ ] 5a. CLI-команда `status`
- [ ] 5b. Сохранение/восстановление групп окон (поле `grouped` из `clients -j`)
- [ ] 5c. Тесты для `bind_saved_monitors`, `refresh_special_workspaces`, `settle_and_recover`,
      ветки сохранения терминала
- [ ] 5d. (roadmap) Масштабирование геометрии под текущее разрешение мониторов
      (`clients -j` отдаёт `monitor` индексом, `monitors -j` — id+name)