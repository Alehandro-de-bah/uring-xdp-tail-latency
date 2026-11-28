#pragma once

#include <cmath>
#include <cstdint>
#include <stdexcept>
#include <vector>

namespace latency_lab::benchmark {

[[nodiscard]] inline std::int64_t
nearest_rank_percentile(const std::vector<std::int64_t>& sorted_values, double fraction) {
    if (sorted_values.empty()) {
        throw std::invalid_argument("percentile requires at least one sample");
    }
    if (!std::isfinite(fraction) || fraction < 0.0 || fraction > 1.0) {
        throw std::invalid_argument("percentile fraction must be between zero and one");
    }

    const auto rank =
        static_cast<std::size_t>(std::ceil(fraction * static_cast<double>(sorted_values.size())));
    const auto index = rank == 0 ? 0 : rank - 1;
    return sorted_values[index];
}

} // namespace latency_lab::benchmark
