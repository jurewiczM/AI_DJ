# djai build orchestration.
#
#   make            build the native DSP library
#   make test       run the test suite (builds native first, tests both paths)
#   make install    editable install with dev+voice extras into .venv
#   make clean      remove build artifacts

CC      ?= cc
CFLAGS  ?= -O2 -Wall -Wextra -std=c11
PY      := .venv/bin/python

NATIVE  := native/libdjaidsp.so

.PHONY: all native test install clean

all: native

native: $(NATIVE)

$(NATIVE): native/dsp.c
	$(CC) $(CFLAGS) -shared -fPIC -o $@ $< -lm

install:
	$(PY) -m pip install -e ".[dev,voice]"

test: native
	$(PY) -m pytest tests/ -q
	DJAI_NO_NATIVE=1 $(PY) -m pytest tests/ -q

clean:
	rm -f $(NATIVE)
