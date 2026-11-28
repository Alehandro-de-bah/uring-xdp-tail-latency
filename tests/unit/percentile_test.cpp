#include "latency_lab/benchmark/percentile.hpp"

#include <cstdint>
#include <iostream>
#include <stdexcept>
#include <vector>

namespace {

int fail(const char* message) {
    std::cerr << message << '\n';
    return 1;
}

} // namespace

int main() {
    using latency_lab::benchmark::nearest_rank_percentile;

    const std::vector<std::int64_t> samples{10, 20, 30, 40};
    if (nearest_rank_percentile(samples, 0.0) != 10 ||
        nearest_rank_percentile(samples, 0.50) != 20 ||
        nearest_rank_percentile(samples, 1.0) != 40) {
        return fail("nearest-rank percentile returned an unexpected sample");
    }

    try {
        static_cast<void>(nearest_rank_percentile({}, 0.5));
        return fail("empty percentile sample set should be rejected");
    } catch (const std::invalid_argument&) {
    }

    try {
        static_cast<void>(nearest_rank_percentile(samples, 1.1));
        return fail("out-of-range percentile fraction should be rejected");
    } catch (const std::invalid_argument&) {
    }

    return 0;
}
