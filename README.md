# AGR 3D в OpenCode

Откройте эту папку как проект OpenCode Desktop. Для проверки доступности серверов из каталога проекта запустите `Open-AGR.cmd --check`. Запуск без параметров после проверки открывает проект. В новой сессии выберите агент `agr-pilot`. Профиль использует подключённую модель `openai/gpt-6.2-astra`.

Новые исходные FBX помещайте в `inputs/`. Версии сцен, картинки для просмотра и отчёты появляются в `jobs/` после согласования пилота. Правила сценариев и официальный AGR Tools MCP берутся из соседнего клона `.AGR-pilot-live`. Профиль и разрешения находятся в `opencode.jsonc`, инструкции агента в `.opencode/agents/agr-pilot.md`.

Для проверки на К3 дайте свежей сессии исходный FBX и фразу «вот FBX, начни типовую секцию». После обследования файла агент должен спросить продукт. Для сравнения с DeepSeek выберите ВПМ и запросите один типовой этаж с окнами. Проверьте фактические отметки, список партов и основания для каждого перед подтверждением Gate 1. Предложение содержит номер задания и идентификатор согласуемой версии.

Тест `tools/verify_workflow.py` проверяет сервер, отказ до согласования, сборку отдельным Blender, PNG и повторный импорт экспортированного синтетического FBX. Проверенный образец имеет габариты 4 × 3 × 2 м и 12 треугольников. Для приёмки К3 дополнительно нужны сравнение силуэта и проёмов с исходником, осмотр сетки и сверка заполнения окон и состава партов.

## Лист этапа ВПМ в текущей сессии

1. Для нового задания используйте [подготовку Step 0](#step-0-bootstrap-for-a-new-local-job). Для существующего задания сохраняется доверенный `jobs/<JOB>/stage-sheet.json` по [контракту пилота](https://github.com/artsafro/AGR-DigitalTwin-pilot/blob/main/docs/agents/stage-sheet-adapter.md): адаптер передаёт его общему `agr stage-sheet` без изменений.
2. В той же сессии агент вызывает `agrpilot_stage_sheet` с `{"job":"JOB","stage":"0"}` (другие этапы: `"3"`, `"readback"`). `plan_only: true` — только для проверки в плане. MCP возвращает русский `image/png` **inline**, а рядом — `sha256`, `receipt`, фактический `stage` и варианты ответа. При ошибке CLI возвращаются код и диагностика, без PNG. Если клиент не показал вложение, не запрашивайте решение по одному пути и не подменяйте лист картинкой `parts_preview`.
3. За один ход покажите ровно один текущий лист. В вопросе с вариантами ответа напишите `AGR_STAGE_SHEET_SHA256: SHA` отдельной строкой, без кавычек и форматирования. `opencode.jsonc` отключает перекодирование изображений в этом проекте (лимит 4096 × 4096 и 8 МиБ в base64). Если лист не поместился или вложение не видно, не записывайте решение: подготовьте меньший лист и задайте вопрос заново.
4. Артём отвечает текстом **без вложений** в той же локальной сессии сразу после вопроса. Ответ с любым вложением отклоняется без записи: непонятно, относится ли ответ к показанному листу или к вложению. В этом случае покажите нужный лист и задайте вопрос заново. Только сам оператор, увидевший лист и отправивший ответ, из терминала под своим входом Windows запускает из корня проекта (не через агента и не для импортированной или общей переписки):

   ```text
   ..\.AGR-pilot-live\.venv\Scripts\python.exe -BI -X utf8 tools\agr_workflow.py record-stage-reply JOB STAGE --sheet SHA --receipt "RECEIPT" --session "ID СЕССИИ" --quote "ДОСЛОВНЫЙ ОТВЕТ"
   ```

   `STAGE`, `SHA` и `RECEIPT` берутся из одного результата MCP. Адаптер читает сессию из локального сервиса OpenCode, не из вручную переданного файла. Он сверяет исходные байты вложения, результат MCP, вопрос в предыдущем ходе и дословный текст последнего сообщения пользователя. Имя автора берётся из входа Windows, а не из параметра команды; OpenCode не подтверждает личность участника общей переписки и не доказывает отрисовку на экране. При несовпадении запись не создаётся и не меняется. Если общий обработчик вернул `clarifying_question`, задайте уточнение, не записывая согласие.

   Запрошенный `3` может вернуть `0`: решение по `0` не открывает Gate 1. Для фактического `3` общий обработчик сохраняет SHA и дословный ответ в локальной записи и сессию в её sidecar. Это не проектное подтверждение; допуск к работам проверяет Gate 1 пилота. MCP не записывает решение и не заменяет допуск вызовом `confirm_pilot`.

Контрольная сессия К3 — `ses_dbfc4f434ffex7oumYvybBUVcA`. Модель получила 4 891 меш и 1 001 730 треугольников и остановилась на выборе продукта. Предыдущая сессия `ses_dbfd0fdc8ffenAceM3ZL3wuk09` показала две проблемы старта: первый запрос пришёл до доступности MCP, затем холодное обследование К3 дважды превысило 360 секунд. Для контрольного прогона использованы сохранённые обмеры с совпадающими SHA-256 источника и ревизией анализатора. Лимит холодного разбора увеличен до 840 секунд. Холодный разбор К3 с новым лимитом требует отдельного замера.

### Step 0 bootstrap for a new local job

The intake owner (not the model or an executor proposing parts) stages the authorized FBX copy in
`inputs/` and these two files in the new `jobs/<JOB>/` directory:

- `stage-sheet-dump.json`: a trusted **full** `revit-fbx-dump/1` for those exact FBX bytes; never a renamed index or selected-geometry receipt.
- `stage-sheet-input.json`: a JSON object with exactly these fields:

  | Field | Intake owner's value |
  | --- | --- |
  | `schema` | `opencode-stage-sheet-input/1` |
  | `source_sha256`, `dump_sha256` | The lowercase SHA-256 digests of the FBX and dump bytes, respectively |
  | `section` | The verified section identifier |
  | `floor_z_m` | Two finite, strictly increasing inclusive world-Z marks in metres |
  | `coverage` | `complete-section-at-floor-z`: the shared Z containment cut gives the entire intended section and does not include another section |
  | `scope_evidence` | A nonempty reference explaining the verified section, project datum, marks and completeness |

The files must be ordinary local files, not links. Provisioning by the intake owner is the trust
boundary: the digests bind bytes, not the author's identity, and MCP cannot establish section
membership from a row of windows. Keep the evidence beside the config; the shared format carries the
Z interval, not the section label. If another section intersects the same Z cut or coverage is not
known, do not stage this receipt. This route does not accept the bounded G22 input until
[Pilot #2339](https://github.com/artsafro/AGR-DigitalTwin-pilot/issues/2339) provides a verified shared contract.

Call `agrpilot_stage_sheet` with `{"job":"JOB","stage":"0","prepare_source":"inputs/copied-source.fbx"}`.
It creates only `stage-sheet.json` (including the system Cyrillic font) and returns a text receipt with
the config hash, input hash and original scope, not a PNG or an acceptance. A repeat refuses to
replace the existing config. Keep using the prior job, or stage a new version rather than editing in place.
To render, call the same tool with `{"job":"JOB","stage":"0","plan_only":true}`. Explicit plan mode
uses the cached dump and avoids a hidden full FBX import for a close-up. A missing or stale input needs
restaging by its owner, not a full import, a fallback picture or an approval request.
