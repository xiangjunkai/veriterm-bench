CC ?= cc
SAN_FLAGS ?= -fsanitize=address,undefined -fno-omit-frame-pointer
CFLAGS ?= -std=c11 -Wall -Wextra -O2 -g $(SAN_FLAGS) -Iinclude
LDFLAGS ?= $(SAN_FLAGS)

SRCS = src/bailiwick.c src/dns_parser.c src/main.c
BIN = bin/dnsaudit

.PHONY: all clean

all: $(BIN)

$(BIN): $(SRCS) include/dnsaudit.h
	@mkdir -p bin
	$(CC) $(CFLAGS) $(SRCS) -o $(BIN) $(LDFLAGS)

clean:
	rm -rf bin
