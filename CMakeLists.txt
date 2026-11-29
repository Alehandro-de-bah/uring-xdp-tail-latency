cmake_minimum_required(VERSION 3.20)

project(uring_xdp_tail_latency
    VERSION 0.1.0
    DESCRIPTION "Experimental framework for io_uring and XDP tail-latency evaluation"
    LANGUAGES CXX
)

include(CTest)

option(LATENCY_LAB_ENABLE_XDP "Build the optional libbpf XDP backend when dependencies exist" ON)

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

    find_program(CLANG_BPF_EXECUTABLE NAMES clang)
    if(CLANG_BPF_EXECUTABLE)
        execute_process(
            COMMAND "${CLANG_BPF_EXECUTABLE}" -print-targets
            OUTPUT_VARIABLE CLANG_BPF_TARGETS
            ERROR_QUIET
        )
    endif()
    pkg_check_modules(LIBBPF QUIET IMPORTED_TARGET libbpf)
    pkg_check_modules(LIBELF QUIET IMPORTED_TARGET libelf)
    find_package(ZLIB QUIET)

    if(LATENCY_LAB_ENABLE_XDP AND CLANG_BPF_EXECUTABLE AND CLANG_BPF_TARGETS MATCHES "bpf" AND
       TARGET PkgConfig::LIBBPF AND TARGET PkgConfig::LIBELF AND ZLIB_FOUND)
        set(XDP_OBJECT "${CMAKE_CURRENT_BINARY_DIR}/xdp/xdp_filter.bpf.o")
        set(XDP_BPF_INCLUDE_ARGS)
        if(CMAKE_LIBRARY_ARCHITECTURE AND
           EXISTS "/usr/include/${CMAKE_LIBRARY_ARCHITECTURE}/asm/types.h")
            list(APPEND XDP_BPF_INCLUDE_ARGS "-I/usr/include/${CMAKE_LIBRARY_ARCHITECTURE}")
        endif()
        add_custom_command(
            OUTPUT "${XDP_OBJECT}"
            COMMAND "${CMAKE_COMMAND}" -E make_directory "${CMAKE_CURRENT_BINARY_DIR}/xdp"
            COMMAND "${CLANG_BPF_EXECUTABLE}" -O2 -g -target bpf
                ${XDP_BPF_INCLUDE_ARGS}
                -c "${PROJECT_SOURCE_DIR}/xdp/xdp_filter.bpf.c"
                -o "${XDP_OBJECT}"
            DEPENDS "${PROJECT_SOURCE_DIR}/xdp/xdp_filter.bpf.c"
            VERBATIM
        )
        add_custom_target(xdp_program DEPENDS "${XDP_OBJECT}")

        add_library(latency_xdp
            src/xdp/xdp_attachment.cpp
        )
        add_dependencies(latency_xdp xdp_program)
        target_include_directories(latency_xdp
            PUBLIC
                $<BUILD_INTERFACE:${PROJECT_SOURCE_DIR}/include>
        )
        target_compile_features(latency_xdp PUBLIC cxx_std_20)
        target_compile_definitions(latency_xdp PRIVATE
            LATENCY_LAB_DEFAULT_XDP_OBJECT="${XDP_OBJECT}"
        )
        target_link_libraries(latency_xdp
            PRIVATE
                PkgConfig::LIBBPF
                PkgConfig::LIBELF
                ZLIB::ZLIB
        )
    else()
        message(STATUS "XDP backend disabled; enable it and provide clang BPF, libbpf, libelf and zlib")
    endif()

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
    if(TARGET latency_xdp)
        target_link_libraries(latency_io_uring PRIVATE latency_xdp)
        target_compile_definitions(latency_io_uring PRIVATE LATENCY_LAB_HAS_XDP)
    endif()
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
    if(TARGET latency_xdp)
        list(APPEND LATENCY_LAB_WARNING_TARGETS latency_xdp)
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
    include/latency_lab/xdp/xdp_attachment.hpp
    benchmarks/component_benchmarks.cpp
    src/benchmark/tcp_benchmark.cpp
    src/config/experiment_config.cpp
    src/http/http_request_parser.cpp
    src/io_uring/tcp_echo_server.cpp
    src/xdp/xdp_attachment.cpp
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
            add_test(
                NAME experiment_telemetry
                COMMAND Python3::Interpreter
                    "${PROJECT_SOURCE_DIR}/tests/unit/test_experiment_telemetry.py"
            )
            add_test(
                NAME experiment_runner_integration
                COMMAND Python3::Interpreter
                    "${PROJECT_SOURCE_DIR}/tests/integration/experiment_runner_test.py"
                    "$<TARGET_FILE:latency_lab>"
            )
        else()
            message(WARNING "Python 3 not found; TCP echo integration test will not be registered")
        endif()
    endif()
endif()
