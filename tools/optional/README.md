# Дополнительные инструменты AGR для OpenCode

Среда Python находится в `modules/.venv`. Проверки подключаются через проектный MCP `agrqa` и читают файлы из указанных ниже папок относительно корня проекта.

| Инструмент | Вход и результат |
|---|---|
| `mesh_topology` | Один объект по точному имени внутри `jobs/**/*.blend` или отдельный PLY/STL в `jobs/`. Возвращает число граничных и неманифолдных рёбер, неманифолдных вершин и пересекающихся треугольников. Индексы граней для Blender относятся к вычисленному мешу с учётом модификаторов. В проверку входят пересечения внутри выбранного объекта. |
| `ifc_storeys` | IFC в `inputs/` или `jobs/`. Возвращает этажи, STEP ID, GUID и отметки в исходных единицах проекта. |
| `validate_ids` | IFC и файл требований IDS в `inputs/` или `jobs/`. Результат содержит статус и количество применимых сущностей по каждой спецификации. |
| `validate_glb` | Самодостаточный бинарный GLB в `inputs/` или `jobs/`. Возвращает сводку и сообщения Khronos Validator. |

Установлены PyMeshLab 2025.7.post1, IfcMCP (пакет `ifcopenshell-mcp`) 0.9.0, IfcTester 0.9.0 и Khronos glTF Validator 2.0.0-dev.3.10. Python-пакеты получены из PyPI, валидатор из npm. Версии зависимостей Python перечислены в `modules/requirements-installed.txt`, npm записал версии в `modules/gltf/package-lock.json`.

MCP for Blender 2.4.1 установлен в отдельном профиле `modules/blender-profile`. По команде `tools/optional/Open-IsolatedBlender.cmd` открывается отдельный Blender с пустой тестовой сценой и локальным портом 19884. Сервер MCP для такого просмотра запускается из Python проекта командой `modules\.venv\Scripts\python.exe -m blender_mcp --port 19884` с переменной `BLENDER_MCP_DISABLE_TELEMETRY=1`. В моделирующей сессии используется одобренный исполнитель AGR.

Проверки от 4 декабря 2026. Из корня проекта:

```powershell
& modules/.venv/Scripts/python.exe -B tools/optional/verify_modules.py
& modules/.venv/Scripts/python.exe -B tools/optional/verify_viewport.py
```

В первом тесте через STDIO обработаны PLY и объект Cube в отдельном .blend (12 треугольников, 0 неманифолдных рёбер), IFC4 с одним этажом L1 на отметке 3,15, IDS с одним применимым объектом и корректный GLB с 0 ошибок. Второй тест получил через MCP `get_scene_info` объект `AGR_Review_Cube` размером 2 × 2 × 2 в отдельном Blender 5.1 на порту 19884, затем закрыл запущенный им процесс.
