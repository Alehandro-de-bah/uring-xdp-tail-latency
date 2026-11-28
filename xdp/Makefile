CLANG ?= clang
ARCH_INCLUDE_DIR ?= /usr/include/$(shell uname -m)-linux-gnu
CFLAGS ?= -O2 -g -Wall -Werror -target bpf

TARGET := xdp_filter.bpf.o
SOURCE := xdp_filter.bpf.c

.PHONY: all clean

all: $(TARGET)

$(TARGET): $(SOURCE)
	$(CLANG) $(CFLAGS) -I$(ARCH_INCLUDE_DIR) -c $< -o $@

clean:
	rm -f $(TARGET)
