#include "latency_lab/benchmark/percentile.hpp"
#include "latency_lab/config/experiment_config.hpp"
#include "latency_lab/http/http_request_parser.hpp"

#include <benchmark/benchmark.h>

#include <cstdint>
#include <numeric>
#include <string>
#include <vector>

namespace {

void BM_ParseHttpRequest(benchmark::State& state) {
    const std::string request =
        "POST /benchmark HTTP/1.1\r\nHost: localhost\r\nContent-Length: 16\r\n"
        "Connection: keep-alive\r\n\r\n0123456789abcdef";
    for (auto _ : state) {
        static_cast<void>(_);
        auto parsed =
            latency_lab::http::parse_http_request(request.data(), request.size(), request.size());
        benchmark::DoNotOptimize(parsed);
    }
    state.SetBytesProcessed(state.iterations() * static_cast<std::int64_t>(request.size()));
}
BENCHMARK(BM_ParseHttpRequest);

void BM_ValidateExperimentConfig(benchmark::State& state) {
    std::uint32_t batch_size = 1;
    for (auto _ : state) {
        static_cast<void>(_);
        auto config = latency_lab::config::ExperimentConfig{};
        config.io_uring.batch_size = batch_size;
        auto errors = config.validate();
        benchmark::DoNotOptimize(errors);
        batch_size = batch_size == config.io_uring.queue_depth ? 1 : batch_size + 1;
    }
}
BENCHMARK(BM_ValidateExperimentConfig);

void BM_NearestRankPercentile(benchmark::State& state) {
    std::vector<std::int64_t> samples(100'000);
    std::iota(samples.begin(), samples.end(), std::int64_t{0});
    std::uint64_t iteration = 0;
    for (auto _ : state) {
        static_cast<void>(_);
        const auto fraction = static_cast<double>(iteration % 100) / 100.0;
        auto result = latency_lab::benchmark::nearest_rank_percentile(samples, fraction);
        benchmark::DoNotOptimize(result);
        ++iteration;
    }
    state.SetItemsProcessed(state.iterations());
}
BENCHMARK(BM_NearestRankPercentile);

} // namespace

BENCHMARK_MAIN();
