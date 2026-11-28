# Правила ведения задач, веток и Pull Request

Этот документ описывает единый рабочий процесс для репозитория `uring-xdp-tail-latency`: оформление GitHub Issues, именование веток, правила коммитов и порядок закрытия задач через Pull Request в `main`.

---

## 1. Правила оформления и именования Issues

### Формат заголовка Issue
Заголовок должен начинаться с тега области в квадратных скобках и формулироваться в повелительном или отглагольном стиле:

```text
[<type>] <Краткое и конкретное описание задачи>
```

Допустимые типы `<type>`:
- `feat` — новая функциональность C++-сервиса, eBPF/XDP, бенчмарка или стенда;
- `exp` — планирование, запуск и протоколирование вычислительных экспериментов;
- `analysis` — обработка результатов, статистика, графики в Jupyter и отчёты;
- `fix` — исправление ошибки в коде, тестах или сборке;
- `perf` — точечная оптимизация производительности без изменения контрактов;
- `test` — добавление unit-, интеграционных тестов или микробенчмарков;
- `docs` — документация, методика, модели и спецификации;
- `chore` / `ci` — инфраструктура, CMake, форматирование, CI-проверки.

Примеры:
- `[feat] Добавить поддержку SQPOLL и батчинга SQE в io_uring-сервер`
- `[exp] Провести серию прогонов baseline vs io_uring + XDP под нагрузкой wrk2`
- `[docs] Описать формальную модель пути запроса и управляемые параметры`

### Обязательная структура Issue
Каждая задача должна содержать:
1. **Контекст / связь с целью исследования** — какая задача из `docs/research-proposal.md` решается.
2. **Объём работ (Checklist)** — конкретные шаги реализации.
3. **Критерии приёмки (Definition of Done)** — проверяемый результат (тесты, метрики, артефакты CSV/графики, документация).
4. **Зависимости** — ссылки на блокирующие issues (`Blocked by #...`), если они есть.

### Рекомендуемые Labels
- По области: `io_uring`, `ebpf-xdp`, `benchmark`, `analysis`, `experiment`, `docs`, `testing`
- По приоритету/этапу: `phase-1-core`, `phase-2-xdp`, `phase-3-experiments`, `phase-4-optimization`

---

## 2. Правила именования веток (Branches)

На каждую задачу (Issue) создаётся **отдельная ветка от актуального `main`**. Прямые коммиты в `main` не допускаются.

### Формат имени ветки
```text
<type>/<issue-id>-<short-kebab-slug>
```

Где:
- `<type>` — совпадает с типом issue (`feat`, `exp`, `analysis`, `fix`, `perf`, `test`, `docs`, `chore`);
- `<issue-id>` — номер GitHub Issue (например, `12`);
- `<short-kebab-slug>` — 2–5 слов на латинице в нижнем регистре через дефис.

Примеры:
- `feat/2-iouring-sqpoll-batching`
- `feat/4-xdp-packet-filter`
- `exp/10-baseline-vs-xdp-runs`
- `docs/1-request-pipeline-model`

### Создание ветки от `main`
```bash
git checkout main
git pull origin main
git checkout -b feat/2-iouring-sqpoll-batching
```

---

## 3. Правила коммитов

Используется стиль **Conventional Commits** с привязкой к компоненту:

```text
<type>(<scope>): <краткое описание в настоящем времени>
```

Примеры:
- `feat(io_uring): enable SQPOLL option in ExperimentConfig and server`
- `feat(xdp): add basic XDP drop/pass filter with BPF map counters`
- `test(config): validate sq_thread_idle bounds in experiment_config_test`
- `docs(model): document io_uring and XDP pipeline parameters`

Требования к коммитам:
- Один коммит — одно логическое изменение;
- C++-код отформатирован по `.clang-format` (`cmake --build build --target format`);
- Не коммитить временные каталоги сборки (`/build`) и случайные артефакты.

---

## 4. Pull Request и закрытие Issues

### Открытие PR
1. Убедиться, что перед открытием PR выполнены проверки:
   - Сборка в Release: `cmake -S . -B build -DCMAKE_BUILD_TYPE=Release && cmake --build build --parallel`
   - Тесты: `ctest --test-dir build --output-on-failure`
   - Форматирование C++: `cmake --build build --target format-check`
2. Открыть PR из ветки `<type>/<issue-id>-...` в `main`.
3. В описании PR **обязательно** указать ключевое слово GitHub для автоматического закрытия issue:
   ```markdown
   Closes #<issue-id>
   ```
   *(Допустимы также `Fixes #<issue-id>` или `Resolves #<issue-id>`. Без одного из этих слов GitHub не закроет issue автоматически при слиянии PR.)*

### Слияние и удаление ветки
1. После прохождения проверок и ревью выполнить **Squash and merge** (или **Merge pull request**) в `main`.
2. GitHub автоматически переведёт связанный Issue в статус `Closed`.
3. Удалить ветку сразу после слияния:
   - На GitHub: нажать **Delete branch** в интерфейсе PR (или включить настройку репозитория *Automatically delete head branches*);
   - Локально:
     ```bash
     git checkout main
     git pull origin main
     git branch -d feat/2-iouring-sqpoll-batching
     ```

### Закрытие Issue без PR (исключения)
Issue закрывается вручную только если:
- задача потеряла актуальность / дублирует другую (`Closed as not planned` с комментарием и ссылкой на заменяющий issue);
- задача чисто организационная и выполнена без изменений в репозитории (в комментарии прикладывается итог/ссылка на результат).
