#ifndef CXXZARLIB_CONTROLS_INTERNAL_HPP
#define CXXZARLIB_CONTROLS_INTERNAL_HPP

#include "cxxzarlib/controls.hpp"
#include "czarlib.h"

namespace cxxzarlib {
int reader_with_callbacks(const czarlib_stream &archive, const std::string &operation,
                          const std::string &options, const ArchiveCallbacks &callbacks,
                          char **response, char **error);
}

#endif
