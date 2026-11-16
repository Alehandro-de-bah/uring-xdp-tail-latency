cmake_minimum_required(VERSION 3.20)

project(uring_xdp_tail_latency
    VERSION 0.1.0
    DESCRIPTION "Experimental framework for io_uring and XDP tail-latency evaluation"
    LANGUAGES CXX
)

include(CTest)

add_library(latency_core
    src/config/experiment_config.cpp
)
add_library(latency::core ALIAS latency_core)

target_include_directories(latency_core
    PUBLIC
        $<BUILD_INTERFACE:${PROJECT_SOURCE_DIR}/include>
)
target_compile_features(latency_core PUBLIC cxx_std_20)

add_executable(latency_lab
    app/main.cpp
)
target_link_libraries(latency_lab PRIVATE latency::core)

if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    foreach(target latency_core latency_lab)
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
    include/latency_lab/config/experiment_config.hpp
    src/config/experiment_config.cpp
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
endif()
