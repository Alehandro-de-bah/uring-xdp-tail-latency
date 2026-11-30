# Руководство по воспроизведению экспериментов

Документ описывает полный рабочий процесс: от подготовки WSL2 до запуска матриц,
проверки валидности и построения графиков. Все команды выполняются из корня
репозитория `/home/aleksey/uring-xdp-tail-latency`, если не указано иное.

## 1. Что и зачем запускается

Стенд состоит из `latency_lab` (HTTP keep-alive сервер на `io_uring`), `wrk2`
(open-loop генератор с заданным RPS), опционального UDP-шума и XDP-фильтра.
Измеряется P99 HTTP-задержки. Сравнение всегда строится относительно `baseline`.

Для научно корректного запуска нельзя менять внутри одной серии бинарник, ядро,
CPU affinity, governor, число потоков, число TCP-соединений, интерфейс или адреса.
Невалидный запуск не удаляется: он остаётся в артефактах с причиной ошибки, а
runner/оркестратор создаёт новую попытку.

## 2. Подготовка окружения

Рекомендуется Ubuntu в WSL2 и размещение репозитория в Linux-файловой системе,
например `/home/...`, а не `/mnt/c` или OneDrive. Для сборки и экспериментов нужны:

```bash
sudo apt update
sudo apt install build-essential cmake clang clang-format pkg-config \
  liburing-dev libbpf-dev libelf-dev zlib1g-dev libbenchmark-dev \
  iproute2 iputils-ping netcat-openbsd linux-tools-common linux-tools-generic \
  bpftrace
```

Проверьте инструменты и ядро:

```bash
uname -a
clang --version
cmake --version
pkg-config --modversion liburing
command -v wrk2
command -v bpftool || true
command -v perf || true
```

`wrk2` не входит в данный репозиторий. Укажите его полный путь через `--wrk2`, если
он не находится в `PATH`. XDP backend собирается только если одновременно доступны
clang с BPF backend, `libbpf`, `libelf` и zlib. Проверить наличие цели можно после
конфигурации CMake:

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_EXPORT_COMPILE_COMMANDS=ON
cmake --build build --parallel
test -f build/xdp/xdp_filter.bpf.o && echo 'XDP backend собран' || \
  echo 'XDP backend не собран'
```

Если XDP не нужен, его можно явно отключить: `-DLATENCY_LAB_ENABLE_XDP=OFF`.

## 3. Проверка сборки до эксперимента

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_EXPORT_COMPILE_COMMANDS=ON
cmake --build build --parallel
ctest --test-dir build --output-on-failure
./build/latency_lab --help
```

Проверка HTTP выполняется в двух терминалах. В первом:

```bash
./build/latency_lab serve --bind 127.0.0.1 --port 9000 \
  --protocol http --response-body-size 64
```

Во втором:

```bash
curl -i http://127.0.0.1:9000/
```

После проверки остановите сервер `Ctrl-C`. Для XDP нельзя использовать `drop` без
понимания, что правило действует на весь входящий трафик выбранного интерфейса.

## 4. Один воспроизводимый loopback-запуск

Это минимальный smoke-тест runner. Он запускает и останавливает сервер сам,
сохраняет артефакты в `results/smoke/` и не является статистическим выводом:

```bash
python3 scripts/run_experiment.py \
  --binary ./build/latency_lab --wrk2 wrk2 \
  --host 127.0.0.1 --bind 127.0.0.1 --port 9000 \
  --rps 2500 --threads 4 --connections 128 \
  --warmup-seconds 15 --duration-seconds 70 \
  --queue-depth 256 --batch-size 32 --response-body-size 64 \
  --output-dir results/smoke --run-name baseline-smoke
```

Проверьте результат:

```bash
find results/smoke -maxdepth 1 -type f -print | sort
grep -E 'Requests/sec|Socket errors|Non-2xx|Detailed Percentile' \
  results/smoke/*.wrk2.txt
python3 -m json.tool results/smoke/*.meta.json >/dev/null
```

Минимальная проверка успешного эксперимента: metadata имеет `status=completed`,
есть CSV, `*.wrk2.txt`, server log, минимум 100 000 наблюдений, throughput не
ниже 95% цели и нулевые ошибки `wrk2`.

## 5. Полная loopback-матрица Issue #9/10

Сначала проверьте план без запуска измерений:

```bash
python3 scripts/run_experiment_matrix.py \
  --matrix experiments/issue-9-matrix.json --output-dir results/issue-10 \
  --xdp-interface lo --noise-host 127.0.0.1 --dry-run
```

В `series-manifest.json` должны появиться 60 запланированных записей. После
проверки запускайте серию:

```bash
python3 scripts/run_experiment_matrix.py \
  --matrix experiments/issue-9-matrix.json --output-dir results/issue-10 \
  --binary ./build/latency_lab --wrk2 wrk2 \
  --xdp-interface lo --noise-host 127.0.0.1
```

Оркестратор рандомизирует порядок по seed из JSON, делает cooldown, выполняет до
трёх попыток для невалидной реплики и записывает команду и итог каждой попытки.

## 6. Независимая loopback holdout-проверка

```bash
python3 scripts/run_experiment_matrix.py \
  --matrix experiments/issue-11-validation-matrix.json \
  --output-dir results/issue-11-validation-$(date -u +%Y%m%dT%H%M%SZ) \
  --binary ./build/latency_lab --wrk2 wrk2 \
  --xdp-interface lo --noise-host 127.0.0.1
```

В матрице задано 10 реплик baseline и кандидата для каждого из трёх профилей.
Перед запуском зафиксируйте фактический путь `--output-dir` в лабораторном журнале.

## 7. Реальный XDP DROP на изолированном veth

Создайте пару network namespace и veth:

```bash
sudo ./scripts/setup_issue_11_veth.sh
sudo ip netns exec i11-client ping -c 3 198.18.11.2
```

Серверный namespace имеет HTTP-адрес `198.18.11.2` и отдельный адрес шума
`198.18.11.3`; клиентский namespace — `198.18.11.1`. Имя интерфейса для XDP —
`veth-i11s`, потому что attach выполняется в серверном namespace:

```bash
sudo ip netns exec i11-client python3 scripts/run_experiment_matrix.py \
  --matrix experiments/issue-11-veth-holdout-matrix.json \
  --output-dir results/issue-11-veth-holdout-$(date -u +%Y%m%dT%H%M%SZ) \
  --binary /home/aleksey/uring-xdp-tail-latency/build/latency_lab \
  --wrk2 wrk2 --host 198.18.11.2 --bind 198.18.11.2 --port 9000 \
  --server-netns i11-server --xdp-interface veth-i11s \
  --noise-host 198.18.11.3 --dry-run
```

После проверки плана уберите `--dry-run` и выполните ту же команду. Для XDP
ожидаются `dropped > 0`, `aborted=0` и нулевая дельта UDP `NoPorts`; для baseline
ожидается положительная дельта `NoPorts`.

После всех запусков обязательно удалите топологию:

```bash
sudo ./scripts/cleanup_issue_11_veth.sh
```

## 8. Анализ результатов

```bash
python3 -m venv .venv-analysis
. .venv-analysis/bin/activate
python -m pip install -r requirements-analysis.txt
jupyter lab analysis/latency_analysis.ipynb
```

В notebook выполните все ячейки сверху вниз; графики появятся в `results/figures/`.
Для конкретной holdout-серии:

```bash
python3 analysis/optimizer.py \
  --results-dir results/issue-11-validation-20261129-run2 \
  --matrix experiments/issue-11-validation-matrix.json \
  --validate-holdout --max-process-cpu-percent 50
```

Оптимизатор анализирует только уже измеренные конфигурации. `best_observed_candidate`
— описательный минимум медианы, а не рекомендация. Поле `recommendation` должно
оставаться `null`, если bootstrap-интервал не лежит полностью ниже нуля.

## 9. Что сохранить в научный архив

Сохраняйте JSON-матрицу, commit проекта, `series-manifest.json`, все CSV,
`*.meta.json`, `*.wrk2.txt`, server logs, версии ядра и инструментов, а также
PDF-графики и вывод оптимизатора. Failed attempts тоже сохраняйте с причиной.
Перед публикацией проверьте число валидных реплик, порог 95% throughput, минимум
100 000 наблюдений и соответствие XDP-счётчиков сценарию.

## 10. Диагностика типовых проблем

`XDP backend unavailable` означает, что CMake не нашёл полный набор зависимостей
или BPF backend clang. `wrk2 executable not found` исправляется установкой `wrk2`
или явным `--wrk2 /absolute/path/to/wrk2`. Недостаток наблюдений означает, что
нужно увеличить длительность измерения или фактически достигнутый throughput, а
не снижать порог. При throughput ниже 95%, ошибках `wrk2`, `cleanup_errors`,
отсутствии telemetry или несовпадении конфигурации запуск невалиден и сначала
должен быть разобран по `.meta.json`, `*.wrk2.txt` и server log.
