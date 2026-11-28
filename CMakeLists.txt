cmake_minimum_required(VERSION 3.20)

project(uring_xdp_tail_latency
    VERSION 0.1.0
    DESCRIPTION "Experimental framework for io_uring and XDP tail-latency evaluation"
    LANGUAGES CXX
)

include(CTest)

add_library(latency_core
    src/config/experiment_config.cpp
    src/http/http_request_parser.cpp
)
add_library(latency::core ALIAS latency_core)

target_include_directories(latency_core
    PUBLIC
        $<BUILD_INTERFACE:${PROJECT_SOURCE_DIR}/include>
)
target_compile_features(latency_core PUBLIC cxx_std_20)

find_package(benchmark QUIET CONFIG)
if(TARGET benchmark::benchmark)
    add_executable(latency_microbenchmarks
        benchmarks/component_benchmarks.cpp
    )
    target_link_libraries(latency_microbenchmarks
        PRIVATE latency::core benchmark::benchmark
    )
    target_compile_features(latency_microbenchmarks PRIVATE cxx_std_20)
else()
    message(STATUS "Google Benchmark not found; latency_microbenchmarks target will not be built")
endif()

add_executable(latency_lab
    app/main.cpp
)
target_link_libraries(latency_lab PRIVATE latency::core)

if(CMAKE_SYSTEM_NAME STREQUAL "Linux")
    find_package(PkgConfig REQUIRED)
    pkg_check_modules(LIBURING REQUIRED IMPORTED_TARGET liburing)

    add_library(latency_benchmark
        src/benchmark/tcp_benchmark.cpp
    )
    target_include_directories(latency_benchmark
        PUBLIC
            $<BUILD_INTERFACE:${PROJECT_SOURCE_DIR}/include>
    )
    target_compile_features(latency_benchmark PUBLIC cxx_std_20)
    target_link_libraries(latency_lab PRIVATE latency_benchmark)
    target_compile_definitions(latency_lab PRIVATE LATENCY_LAB_HAS_LINUX_NETWORK_TOOLS)

    add_library(latency_io_uring
        src/io_uring/tcp_echo_server.cpp
    )
    target_link_libraries(latency_io_uring
        PUBLIC latency::core
        PRIVATE PkgConfig::LIBURING
    )
    target_compile_features(latency_io_uring PUBLIC cxx_std_20)
    target_link_libraries(latency_lab PRIVATE latency_io_uring)
    target_compile_definitions(latency_lab PRIVATE LATENCY_LAB_HAS_IO_URING)
else()
    message(STATUS "io_uring server is available only on Linux; building config-only CLI")
endif()

if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    set(LATENCY_LAB_WARNING_TARGETS latency_core latency_lab)
    if(TARGET latency_microbenchmarks)
        list(APPEND LATENCY_LAB_WARNING_TARGETS latency_microbenchmarks)
    endif()
    if(TARGET latency_benchmark)
        list(APPEND LATENCY_LAB_WARNING_TARGETS latency_benchmark)
    endif()
    if(TARGET latency_io_uring)
        list(APPEND LATENCY_LAB_WARNING_TARGETS latency_io_uring)
    endif()
    foreach(target IN LISTS LATENCY_LAB_WARNING_TARGETS)
        target_compile_options(${target} PRIVATE
            -Wall
            -Wextra
            -Wpedantic
            -Wconversion
            -Wsign-conversion
            -Wshadow
        )
    endforeach()
elseif(MSVC)
    foreach(target latency_core latency_lab)
        target_compile_options(${target} PRIVATE /W4 /permissive-)
    endforeach()
endif()

set(LATENCY_LAB_CXX_FILES
    app/main.cpp
    include/latency_lab/benchmark/tcp_benchmark.hpp
    include/latency_lab/config/experiment_config.hpp
    include/latency_lab/benchmark/percentile.hpp
    include/latency_lab/http/http_request_parser.hpp
    include/latency_lab/io/tcp_echo_server.hpp
    benchmarks/component_benchmarks.cpp
    src/benchmark/tcp_benchmark.cpp
    src/config/experiment_config.cpp
    src/http/http_request_parser.cpp
    src/io_uring/tcp_echo_server.cpp
    tests/unit/http_request_parser_test.cpp
    tests/unit/percentile_test.cpp
    tests/unit/tcp_benchmark_config_test.cpp
    tests/unit/experiment_config_test.cpp
)

find_program(CLANG_FORMAT_EXECUTABLE NAMES clang-format)
if(CLANG_FORMAT_EXECUTABLE)
    add_custom_target(format
        COMMAND "${CLANG_FORMAT_EXECUTABLE}" -i ${LATENCY_LAB_CXX_FILES}
        WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}"
        COMMENT "Formatting C++ sources"
        VERBATIM
    )
    add_custom_target(format-check
        COMMAND "${CLANG_FORMAT_EXECUTABLE}" --dry-run --Werror ${LATENCY_LAB_CXX_FILES}
        WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}"
        COMMENT "Checking C++ formatting"
        VERBATIM
    )
endif()

if(BUILD_TESTING)
    add_executable(experiment_config_test
        tests/unit/experiment_config_test.cpp
    )
    target_link_libraries(experiment_config_test PRIVATE latency::core)
    target_compile_features(experiment_config_test PRIVATE cxx_std_20)

    if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
        target_compile_options(experiment_config_test PRIVATE
            -Wall
            -Wextra
            -Wpedantic
            -Wconversion
            -Wsign-conversion
            -Wshadow
        )
    elseif(MSVC)
        target_compile_options(experiment_config_test PRIVATE /W4 /permissive-)
    endif()

    add_test(NAME experiment_config COMMAND experiment_config_test)

    add_executable(percentile_test
        tests/unit/percentile_test.cpp
    )
    target_link_libraries(percentile_test PRIVATE latency::core)
    target_compile_features(percentile_test PRIVATE cxx_std_20)

    add_executable(http_request_parser_test
        tests/unit/http_request_parser_test.cpp
    )
    target_link_libraries(http_request_parser_test PRIVATE latency::core)
    target_compile_features(http_request_parser_test PRIVATE cxx_std_20)

    if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
        foreach(target percentile_test http_request_parser_test)
            target_compile_options(${target} PRIVATE
                -Wall
                -Wextra
                -Wpedantic
                -Wconversion
                -Wsign-conversion
                -Wshadow
            )
        endforeach()
    elseif(MSVC)
        foreach(target percentile_test http_request_parser_test)
            target_compile_options(${target} PRIVATE /W4 /permissive-)
        endforeach()
    endif()

    add_test(NAME percentile COMMAND percentile_test)
    add_test(NAME http_request_parser COMMAND http_request_parser_test)

    if(TARGET latency_benchmark)
        add_executable(tcp_benchmark_config_test
            tests/unit/tcp_benchmark_config_test.cpp
        )
        target_link_libraries(tcp_benchmark_config_test PRIVATE latency_benchmark)
        target_compile_features(tcp_benchmark_config_test PRIVATE cxx_std_20)

        if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
            target_compile_options(tcp_benchmark_config_test PRIVATE
                -Wall
                -Wextra
                -Wpedantic
                -Wconversion
                -Wsign-conversion
                -Wshadow
            )
        endif()

        add_test(NAME tcp_benchmark_config COMMAND tcp_benchmark_config_test)
    endif()

    if(TARGET latency_io_uring)
        find_package(Python3 COMPONENTS Interpreter QUIET)
        if(Python3_Interpreter_FOUND)
            add_test(
                NAME tcp_echo_integration
                COMMAND Python3::Interpreter
                    "${PROJECT_SOURCE_DIR}/tests/integration/tcp_echo_test.py"
                    "$<TARGET_FILE:latency_lab>"
            )
        else()
            message(WARNING "Python 3 not found; TCP echo integration test will not be registered")
        endif()
    endif()
endif()
