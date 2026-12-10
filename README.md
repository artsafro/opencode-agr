# AGR 3D в OpenCode

Откройте эту папку как проект OpenCode Desktop. Для проверки доступности серверов из каталога проекта запустите `Open-AGR.cmd --check`. Запуск без параметров после проверки открывает проект. В новой сессии выберите агент `agr-pilot`. Профиль использует подключённую модель `openai/gpt-6.2-astra`.

Эта папка — только обвязка: конфигурация `opencode.jsonc`, инструкции агента `.opencode/agents/agr-pilot.md` и запуск `Open-AGR.cmd`. Своей логики сценария здесь нет. Все инструменты публикует единый MCP-сервер ядра `agrcore` из соседнего клона `.AGR-pilot-live` (`python -m dt_ai.cli.core_mcp`, [описание](https://github.com/artsafro/AGR-DigitalTwin-pilot/blob/main/docs/agents/core-mcp.md)). Один инструмент = одна команда `agr` из [каталога команд](https://github.com/artsafro/AGR-DigitalTwin-pilot/blob/main/docs/scenarios/stage-command-catalog.json): тот же JSON и те же коды выхода. Новая команда появляется в OpenCode после попадания в каталог пилота, без правок этой папки. Официальный AGR Tools MCP (`agrtools`) по-прежнему берётся из `.AGR-pilot-live`.

Новые исходные FBX помещайте в `inputs/`, задания — в `jobs/<JOB>/`. Сервер получает `AGR_INTAKE_ROOT` = эта папка, поэтому `agrcore_stage_bootstrap` принимает только ID задания и путь `inputs/<файл>.fbx`.

Проверка тонкости обвязки (из клона пилота):

```text
uv run python tools/state/adapter_thin_check.py <эта папка>
```

## Лист этапа ВПМ в текущей сессии

1. Операторская подготовка: копия FBX в `inputs/`, `jobs/<JOB>/stage-sheet-input.json` и `stage-sheet-dump.json` по [контракту](https://github.com/artsafro/AGR-DigitalTwin-pilot/blob/main/docs/agents/core-mcp.md). Агент вызывает `agrcore_stage_bootstrap`, затем `agrcore_stage_sheet` с `{"job":"<путь к jobs/JOB>","stage":"0","out":"<новая папка>"}`.
2. Покажите ровно один текущий лист (PNG из результата) и задайте вопрос по [контракту листа этапа](https://github.com/artsafro/AGR-DigitalTwin-pilot/blob/main/docs/agents/stage-sheet-adapter.md). Если клиент не показал вложение, решение не запрашивайте.
3. Ответ человека записывает только оператор, не агент: `agr stage-decision` из `.AGR-pilot-live` по тому же контракту. У агента этого инструмента нет.
