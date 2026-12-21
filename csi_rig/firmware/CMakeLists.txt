# CSI rig firmware: one image for every board (design section 7.2).
# Build with ESP-IDF v6.1.1, target esp32c5. See TOOLCHAIN.md.
cmake_minimum_required(VERSION 3.22)

# Each build directory keeps its own sdkconfig, generated from the tracked
# sdkconfig.defaults files. The two link variants must never share one: with a
# shared file ESP-IDF v6.1.1 mixed them, and put the log text on the record port.
if(NOT SDKCONFIG)
    set(SDKCONFIG "${CMAKE_BINARY_DIR}/sdkconfig")
endif()

include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(csi_rig)
