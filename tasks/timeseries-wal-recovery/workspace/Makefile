CC ?= cc
CFLAGS ?= -std=c11 -Wall -Wextra -O2 -Iinclude
LDFLAGS ?= -lsqlite3

SRCS = src/crc32.c src/wal_reader.c src/store.c src/main.c
BIN = bin/walcompact

.PHONY: all clean

all: $(BIN)

$(BIN): $(SRCS) include/wal.h
	@mkdir -p bin
	$(CC) $(CFLAGS) $(SRCS) -o $(BIN) $(LDFLAGS)

clean:
	rm -rf bin
