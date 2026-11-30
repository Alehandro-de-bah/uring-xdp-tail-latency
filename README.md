# uring-xdp-tail-latency

Экспериментальный C++20-проект для исследования совместного влияния `io_uring` и eBPF/XDP на хвостовые задержки сетевого сервиса. Научное обоснование темы, цель и задачи исследования находятся в [docs/research-proposal.md](docs/research-proposal.md). Итоговые выводы приведены в [docs/results-and-recommendations.md](docs/results-and-recommendations.md), а полный пошаговый сценарий воспроизведения — в [docs/experiment-runbook.md](docs/experiment-runbook.md).

> Реализованы TCP echo-сервис и минимальный HTTP/1.1 keep-alive режим на io_uring, базовый closed-loop измеритель TCP RTT с выгрузкой сырых измерений в CSV и опциональное управление XDP при наличии libbpf. HTTP-режим совместим с HTTP-нагрузкой wrk2, но сам по себе не заменяет open-loop измерения.

## Структура проекта

```text
.
├── app/
│   └── main.cpp                         # CLI и запуск сервера
├── analysis/
│   └── latency_analysis.ipynb            # анализ результатов и графики
├── scripts/
│   ├── run_experiment.py                 # open-loop runner wrk2
│   ├── run_experiment_matrix.py           # оркестратор матрицы Issue #9
│   ├── generate_background_noise.py      # rate-limited UDP noise
│   ├── setup_issue_11_veth.sh             # изолированные netns и veth для XDP
│   ├── cleanup_issue_11_veth.sh           # удаление этой тестовой топологии
│   └── experiment_telemetry.py           # Linux environment and resource telemetry
├── docs/
│   ├── architecture-and-parameters.md     # модель пути запроса и параметры эксперимента
│   ├── experiment-methodology.md           # матрица и методика Issue #9
│   ├── research-proposal.md              # обоснование и постановка исследования
│   ├── results-and-recommendations.md    # результаты, ограничения и выводы
│   └── experiment-runbook.md             # пошаговое воспроизведение экспериментов
├── experiments/
│   └── issue-9-matrix.json                 # машиночитаемый план 60 реплик
├── xdp/
│   ├── Makefile                           # сборка eBPF-объектника
│   └── xdp_filter.bpf.c                   # XDP-парсер, фильтр портов и счётчики
├── include/latency_lab/benchmark/
│   └── tcp_benchmark.hpp                 # интерфейс измерителя TCP RTT
├── include/latency_lab/config/
│   └── experiment_config.hpp             # модель конфигурации эксперимента
├── include/latency_lab/xdp/
│   └── xdp_attachment.hpp                 # RAII-управление XDP attach/detach
├── include/latency_lab/io/
│   └── tcp_echo_server.hpp               # интерфейс TCP echo-сервера
├── src/config/
│   └── experiment_config.cpp             # проверка конфигурации
├── src/xdp/
│   └── xdp_attachment.cpp                # libbpf-загрузка, фильтры и счётчики XDP
├── src/benchmark/
│   └── tcp_benchmark.cpp                 # TCP round-trip измеритель и CSV
├── src/io_uring/
│   └── tcp_echo_server.cpp               # асинхронный сервер на liburing
├── tests/unit/
│   ├── experiment_config_test.cpp         # модульные проверки конфигурации сервера
│   └── tcp_benchmark_config_test.cpp      # проверки конфигурации измерителя
├── tests/integration/
│   └── tcp_echo_test.py                   # TCP echo, HTTP keep-alive и параллельные клиенты
├── requirements-analysis.txt              # библиотеки анализа/визуализации
├── .gitignore                             # исключения для артефактов сборки
├── .clang-format                         # единый стиль C++
└── CMakeLists.txt                        # сборка и регистрация тестов
```

Echo-сервер — базовый транспортный стенд: один поток принимает и обрабатывает несколько TCP-соединений через completion queue `io_uring`, ограничивает число одновременных клиентов и завершает работу по SIGINT/SIGTERM. Он слушает только `127.0.0.1` по умолчанию. Сервер Linux-only; конфигурацию проекта можно собирать и на других платформах без io_uring backend.

Целевая модель сетевого пути и пространство параметров экспериментов описаны в [docs/architecture-and-parameters.md](docs/architecture-and-parameters.md).

## Инструменты

- **C++20, CMake** — язык и система сборки.
- **WSL2 с Ubuntu** — Linux-среда для разработки и экспериментов. XDP и профилирование зависят от возможностей ядра и виртуального сетевого интерфейса WSL2; результаты нужно сопровождать сведениями об окружении.
- **liburing** — используется сервером для accept/recv/send операций через `io_uring`.
- **libbpf и eBPF/XDP** — необязательный backend для загрузки программы, настройки правил портов/IPv4, attach к интерфейсу и чтения счётчиков.
- **perf и bpftrace** — анализ CPU и поведения ядра во время экспериментов; не нужны для текущей сборки.
- **Google Benchmark** — опциональные микробенчмарки парсера HTTP, валидации конфигурации и перцентилей.
- **wrk2** — отдельный генератор HTTP-нагрузки с контролируемой скоростью запросов; это нагрузочный генератор, а не unit-test фреймворк.
- **clang-format** — форматирование и проверка стиля C++.

Для текущего Linux-сервера нужны `liburing-dev` и `pkg-config`. Опциональный XDP backend включается при наличии `clang` с BPF backend, `libbpf-dev`, `libelf-dev` и zlib; если любой компонент отсутствует, CMake собирает приложение без XDP backend. Его можно принудительно отключить через `-DLATENCY_LAB_ENABLE_XDP=OFF`. Загрузка/attach требуют возможностей BPF в ядре и соответствующих прав процесса.

Для будущих Linux-компонентов в Ubuntu можно будет установить библиотеки и утилиты так:

```bash
sudo apt update
sudo apt install build-essential cmake clang clang-format pkg-config \
  liburing-dev libbpf-dev libelf-dev zlib1g-dev libbenchmark-dev bpftool bpftrace
```

**Примечание**: если при установке пакета bpftool возникает ошибка `E: Package 'bpftool' has no installation candidate`, то предвариетльно можно установить утилиты от обычного ядра Ubuntu

```bash
sudo apt update
sudo apt install linux-tools-common linux-tools-generic
```

Затем найдём место установки исполняемого файла

```bash
find /usr/lib/linux-tools* -name bpftool
```

После чего создаём ссылку в `/usr/local/bin`

```bash
sudo ln -s /usr/lib/linux-tools/6.8.0-151-generic/bpftool /usr/local/bin/bpftool
```

В конце проверяем версию `bpftool`

```bash
sudo bpftool version
```

`perf` в WSL2 зависит от версии и конфигурации ядра Microsoft; перед экспериментом нужно проверить его доступность отдельно. `wrk2` запускается runner-скриптом как отдельный инструмент нагрузочного стенда, а не как библиотека приложения.

## Сборка и запуск в WSL2

Собирать и особенно проводить измерения рекомендуется из файловой системы Linux (например, `~/projects/uring-xdp-tail-latency`), а не из `/mnt/c` или каталога OneDrive: так меньше влияния файлового обмена и проблем с временными метками. После перехода в корень репозитория:

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release -DCMAKE_EXPORT_COMPILE_COMMANDS=ON
cmake --build build --parallel
ctest --test-dir build --output-on-failure
./build/latency_lab --help
```

`ctest` запускает unit-тесты и интеграционную проверку TCP-сервера и измерителя. Команда `--help` показывает параметры запуска.

Запустить TCP echo-сервер (протокол по умолчанию):

```bash
./build/latency_lab serve --bind 127.0.0.1 --port 9000
```

Для проверки можно отправить строку через `nc` (сервер вернёт те же байты):

```bash
printf 'test\n' | nc 127.0.0.1 9000
```

Параметры `--queue-depth`, `--batch-size`, `--max-connections` и `--buffer-size` задают глубину кольца, размер пакета SQE/CQE, лимит клиентов и размер буфера на клиента. Дополнительные опции `--sqpoll` и `--sq-thread-idle N` включают SQPOLL и задают время простоя его потока в миллисекундах; ненулевой `--sq-thread-idle` допустим только вместе с `--sqpoll`. Опции `--fixed-buffers` и `--fixed-files` независимо регистрируют пулы буферов клиентов и файловые дескрипторы в `io_uring`. Их доступность зависит от ядра и прав процесса, поэтому ошибки регистрации/инициализации выводятся явно. По умолчанию сервер принимает только loopback-подключения; не выставляйте его в сеть без отдельной политики доступа.

Для HTTP/1.1 keep-alive запросов, в том числе от `wrk2`, запустите сервер с `--protocol http`:

```bash
./build/latency_lab serve --bind 127.0.0.1 --port 9000 \
  --protocol http --response-body-size 64
```

Сервер отвечает `200 OK`, принимает обычные запросы с `Content-Length`, сохраняет соединение открытым по умолчанию и закрывает его при `Connection: close` (для HTTP/1.0 — если не запрошен keep-alive). Тело ответа состоит из заданного числа байтов `x`; значение по умолчанию — 0. Размер ответа вместе с HTTP-заголовками должен помещаться в `--buffer-size`. Поддерживаются последовательные и pipelined запросы на одном соединении; запросы с `Transfer-Encoding` не поддерживаются.

XDP выключен по умолчанию. При установленном backend его можно включить явно, указав интерфейс и режим подключения:

```bash
sudo ./build/latency_lab serve --bind 127.0.0.1 --port 9000 \
  --xdp --xdp-interface eth0 --xdp-mode generic \
  --xdp-port 9000:pass --xdp-ip 192.0.2.10:drop
```

`--xdp-mode` принимает `generic` (kernel/SKB mode), `native` (driver/DRV mode) или `hardware` (HW offload mode). Доступность зависит от интерфейса, драйвера и устройства. Для `hardware` требуется поддержка XDP offload, причём конкретная BPF-программа и используемые ею карты также должны поддерживаться драйвером. Неподдерживаемый режим завершится явной ошибкой, без переключения на другой режим. Loopback не предоставляет аппаратный offload. Программа подключается с защитой от замены уже присоединённой XDP-программы.

Опции `--xdp-port PORT:pass|drop` и `--xdp-ip IPv4:pass|drop` можно повторять. Правило IPv4 имеет приоритет над правилом порта; пакеты без совпавшего правила проходят (`XDP_PASS`). При остановке по SIGINT/SIGTERM сервер выводит суммарные `passed`, `dropped` и `aborted` счётчики и открепляет только свою программу. В сборке без XDP backend запрос `--xdp` завершается явной ошибкой. Внимательно проверяйте интерфейс и правила перед использованием `drop`: фильтр действует на весь входящий трафик выбранного интерфейса, а не только на локальные запросы к серверу.

## Микробенчмарки

Google Benchmark подключается опционально: если пакет `benchmark` не найден,
основная сборка проекта продолжается, а цель `latency_microbenchmarks` не создаётся.
Установите `libbenchmark-dev`, затем повторно сконфигурируйте CMake и соберите цель:

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build --target latency_microbenchmarks --parallel
./build/latency_microbenchmarks
```

Набор измеряет разбор HTTP-запроса, проверку конфигурации эксперимента и расчёт
nearest-rank перцентиля на отсортированной выборке. Результаты зависят от
компилятора, параметров сборки и аппаратной платформы; используйте Release и
сравнивайте прогоны только в сопоставимых условиях.

Запустить базовый TCP round-trip эксперимент, пока сервер работает в другом терминале:

```bash
./build/latency_lab bench \
  --host 127.0.0.1 --port 9000 \
  --warmup-seconds 2 --duration-seconds 30 \
  --payload-size 64 --output results/baseline.csv
```

Измеритель использует одно постоянное TCP-соединение и один запрос за раз (closed-loop), прогревает соединение, записывает RTT каждого echo в CSV и выводит P50/P95/P99/P99.9 и достигнутую частоту запросов. Это базовая проверка, а не замена `wrk2`: она не задаёт независимую частоту поступления запросов, не создаёт конкурентную нагрузку и не проверяет HTTP. Не интерпретируйте такой запуск как доказательство поведения при заданной интенсивности или множестве клиентов.

## Анализ результатов в Jupyter

Установить Python-зависимости в активное окружение:

```bash
python3 -m pip install -r requirements-analysis.txt
jupyter lab analysis/latency_analysis.ipynb
```

Notebook сохраняет отдельные CDF/CCDF и time-series графики для корневых CSV
от closed-loop `latency_lab bench`; если таких CSV нет, этот раздел корректно
пропускается. Дополнительно он читает завершённые manifest-серии Issue #10 и
Issue #11, рассчитывает nearest-rank P95/P99/P99.9 внутри каждого прогона и
сравнивает независимые реплики по медиане и IQR. Векторные графики по сценариям,
P99-vs-CPU и holdout bootstrap-интервалы сохраняются в `results/figures/`.
Метод и выводы описаны в
[`docs/results-and-recommendations.md`](docs/results-and-recommendations.md).

## Оптимизация параметров эксперимента

`analysis/optimizer.py` анализирует завершённую серию из `scripts/run_experiment_matrix.py`.
Для заданного профиля он рассчитывает P99 каждого прогона по histogram-CSV, оценивает
факторные эффекты io_uring, XDP и их взаимодействия с bootstrap-интервалами, а затем
ранжирует измеренные конфигурации, которые удовлетворяют заданному бюджету CPU и порогу
throughput из матрицы. Это перебор только уже заданных и измеренных сценариев; новые
значения параметров не генерируются. Подробно описаны расчёты, критерии рекомендации и
пример результата в [документации optimizer](docs/issue-11-optimizer.md):

```bash
python3 analysis/optimizer.py \
  --results-dir results/issue-10 \
  --profile moderate \
  --max-process-cpu-percent 50
```

В примере `50` — иллюстративный предел, замените его на CPU-бюджет своего эксперимента.
Для выбора используются только успешно завершённые прогоны из `series-manifest.json`;
для P99 учитываются взвешенные histogram-наблюдения CSV. Результат ограничен профилями и
конфигурациями, реально включёнными в серию. Поле `recommendation` заполняется, только
если кандидат удовлетворяет ограничениям CPU/throughput и 95%-й bootstrap-интервал
разницы P99 с baseline целиком ниже нуля. Иначе `recommendation` равен `null`, а
`best_observed_candidate` показывает лишь лучший измеренный медианный результат без
утверждения о подтверждённом улучшении. В текущей матрице фактор io_uring означает
совокупный переход baseline -> tuned (`queue_depth`, `batch_size`, fixed buffers/files),
а не независимую оценку каждого параметра. Рекомендация по этой серии не является
независимой валидацией: выбранную конфигурацию всё равно необходимо проверить на новых
повторах и сценариях нагрузки, не участвовавших в выборе.

Для независимой holdout-матрицы Issue #11 используйте отдельный режим анализа после
завершения всех запусков:

```bash
python3 analysis/optimizer.py \
  --results-dir results/issue-11-validation-20261129-run2 \
  --matrix experiments/issue-11-validation-matrix.json \
  --validate-holdout \
  --max-process-cpu-percent 50
```

Для каждого нового профиля baseline сравнивается только с заранее выбранным кандидатом.
Итог `confirmed` возможен, только если кандидат соблюдает ограничения и bootstrap-интервал
улучшения полностью ниже нуля; иначе результат помечается как `inconclusive`,
`candidate_worse` или `constraints_not_met`.
Результаты выполненной holdout-серии Issue #11: [docs/issue-11-holdout-validation.md](docs/issue-11-holdout-validation.md).

## Open-loop эксперимент с wrk2

`scripts/run_experiment.py` выполняет полный цикл: запускает HTTP-сервер, ждёт готовности,
проводит отдельный прогрев и замер `wrk2`, при необходимости одновременно отправляет UDP-фон,
а затем сохраняет CSV, полный вывод `wrk2` (`*.wrk2.txt`) и журнал сервера. Требуются
собранный `build/latency_lab`, исполняемый файл `wrk2` в `PATH` и Python 3. Если бинарник
называется иначе или установлен вне `PATH`, укажите путь через `--wrk2 /полный/путь/к/бинарнику`:

```bash
python3 scripts/run_experiment.py \
  --rps 5000 --threads 4 --connections 128 \
  --warmup-seconds 15 --duration-seconds 60 \
  --noise-bps 10000000 --noise-host 192.0.2.20 --noise-port 9001 \
  --queue-depth 256 --batch-size 32 --run-name baseline
```

`--noise-bps 0` отключает фон. Генератор отправляет UDP-пакеты указанному адресу с заданной
скоростью; чтобы создать нагрузку на реальный сетевой интерфейс, укажите адрес другой машины
в доступной сети. XDP-парсер проекта обрабатывает IPv4/TCP и пропускает UDP, поэтому этот
источник шума создаёт конкуренцию за сеть и обработку пакетов, но не проверяет XDP-фильтрацию
самих фоновых UDP-пакетов. Для XDP добавьте, например, `--xdp-interface eth0 --xdp-mode generic`
и при необходимости повторяемые `--xdp-port PORT:pass|drop` / `--xdp-ip ADDRESS:pass|drop`;
загрузка XDP требует привилегий, поэтому runner с XDP нужно запускать через `sudo`.
Параметры `--sqpoll`, `--sq-thread-idle`, `--fixed-buffers` и `--fixed-files` передаются серверу.

В CSV используются колонки `run_id,sequence,elapsed_ns,latency_ns,payload_bytes`, которые
читает notebook. `wrk2 --latency` предоставляет детальную кумулятивную гистограмму, а не
сырые задержки каждого запроса; runner разворачивает разности `TotalCount` в строки по
верхней границе соответствующего bucket и переводит задержку из миллисекунд `wrk2` в
наносекунды CSV. Поэтому CSV пригоден для существующих графиков и оценки распределения, но
значения задержки квантованы гистограммой `wrk2`, а временная ось восстанавливается по
целевому RPS. Сохраняйте также исходный `*.wrk2.txt` для точных перцентилей и аудита. Runner
блокирует запуск из `/mnt/c` и с обнаруживаемых Windows/shared файловых систем; сохраняйте
артефакты на Linux-файловую систему.

Планирование многофакторной серии из Issue #9 описано в
[`docs/experiment-methodology.md`](docs/experiment-methodology.md). Проверить порядок
и команды без запуска измерений можно через
`python3 scripts/run_experiment_matrix.py --dry-run --xdp-interface <iface>
--noise-host <address>`. Для топологии с отдельными network namespaces передайте
`--server-netns <namespace>`; сам runner должен выполняться в namespace клиента.
Полный запуск выполняет 60 реплик последовательно, с
рандомизацией и паузами охлаждения, проверяет фактическое число наблюдений,
повторяет невалидные реплики до трёх раз и сохраняет результаты в
`series-manifest.json`.

Для каждого прогона рядом с CSV создаётся `<run>.meta.json` со статусом запуска,
версией ядра, типом среды (WSL2, VM, контейнер или bare metal), моделью CPU,
сетевым интерфейсом и точной конфигурацией сервера, `io_uring` и XDP. Файл также
содержит временные ряды CPU, переключений контекста и scheduler run-queue wait
отдельно для сервера и `wrk2`, с UTC timestamp для корреляции. Если ядро
предоставляет `/proc/pressure`, сохраняются гостевые PSI CPU/memory/I/O на
интервалах telemetry. Дополнительно записываются user/system CPU time `wrk2` и
серверные UDP-счётчики network namespace, если он задан. Серверная telemetry
начинается после готовности сервера и охватывает прогрев и нагрузку; CPU процесса
нормирован на одно логическое ядро и может превышать 100%. PSI внутри WSL2 не
показывает планирование на Windows-хосте. Опция `--windows-host-telemetry` включает
синхронный сбор host CPU, дисковых байтов/с и `vmmemWSL` из Windows через PowerShell;
фактический интервал записывается в metadata и raw JSONL. Этот сборщик добавляет
небольшую нагрузку и должен быть одинаково включён во всех сравниваемых прогонах.
XDP-счётчики записываются при штатной остановке.

Для проверки XDP на реальном виртуальном Ethernet-пути WSL2 создайте тестовую
топологию:

```bash
sudo ./scripts/setup_issue_11_veth.sh
```

Скрипт создаёт `i11-client` и `i11-server`, соединённые парой veth в сети
`198.18.11.0/24`; адрес `.2` — HTTP-сервер, `.3` — отдельный IP шума. Запускайте
runner из `i11-client`, сервер — в `i11-server`. В XDP-сценарии правило
`--xdp-ip 198.18.11.3:drop` отбрасывает UDP-шум на отдельный адрес, не затрагивая
HTTP на `198.18.11.2`; native XDP доступен на veth в проверенной WSL2-конфигурации.
Для такой пары ожидаются `dropped > 0` и `Udp NoPorts` delta `0` в серверном
namespace. В baseline без XDP тот же шум должен увеличить `Udp NoPorts`.
Топология очищается явно:

```bash
sudo ./scripts/cleanup_issue_11_veth.sh
```

Необязательный `--perf-stat` подключает `perf stat` к серверу на время замера,
сохраняя результат в `*.perf.stat.txt`:

```bash
python3 scripts/run_experiment.py --rps 5000 --perf-stat
```

Для `bpftrace` передайте путь к пользовательскому скрипту; его вывод сохраняется в
`*.bpftrace.txt`:

```bash
python3 scripts/run_experiment.py --rps 5000 --bpftrace scripts/my-profile.bt
```

Для `perf` и `bpftrace` нужны установленные утилиты и достаточные права ядра.
Ошибка запуска запрошенного профиля отмечается как ошибка эксперимента и
сохраняется в метаданных; JSON также содержит пути и наличие результирующих
артефактов.

## Форматирование

Стиль описан в `.clang-format` (настройки на основе LLVM, отступ 4 пробела, ширина строки 100 символов). Если `clang-format` установлен и найден CMake, доступны цели:

```bash
cmake --build build --target format
cmake --build build --target format-check
```

`format` меняет форматирование исходников; `format-check` только проверяет их и завершится ошибкой при отличиях.

## Сборка XDP-программы

Базовый eBPF/XDP-объектник собирается отдельно от CMake-приложения:

```bash
make -C xdp
```

Команда создаёт `xdp/xdp_filter.bpf.o`; удалить этот локальный артефакт можно командой `make -C xdp clean`.
Карта `port_rules` сопоставляет TCP-порт назначения в host byte order с действием `XDP_PASS` или
`XDP_DROP`. Порт без правила пропускается. Не-IPv4/TCP и фрагментированные пакеты пропускаются,
а усечённые или некорректные Ethernet/IPv4/TCP заголовки возвращают `XDP_ABORTED`.
`packet_counters` — карта `BPF_MAP_TYPE_PERCPU_ARRAY` с отдельными счётчиками `passed`, `dropped`
и `aborted` на CPU.

Отдельная команда `make -C xdp` по-прежнему собирает объектник в `xdp/`; CMake также собирает
его в `build/xdp/` при включённом backend. Для загрузки верификатором и attach нужны права BPF в
ядре. Не attach'ьте XDP к рабочему сетевому интерфейсу без проверки правил и доступа к нему.
