CXX ?= c++
PKG_CONFIG ?= pkg-config
PYTHON ?= python3
FCITX_CFLAGS = $(shell $(PKG_CONFIG) --cflags Fcitx5Module)
FCITX_LIBS = $(shell $(PKG_CONFIG) --libs Fcitx5Module)
CXXFLAGS ?= -O2

.DELETE_ON_ERROR:
.PHONY: all check check-live check-wayland clean

all: build/libenglishguard.so

build/libenglishguard.so: native/englishguard.cpp Makefile
	@mkdir -p build
	@$(PKG_CONFIG) --atleast-version=5.1.23 Fcitx5Module || { echo 'Fcitx 5.1.23+ development files are required'; exit 1; }
	$(CXX) $(CPPFLAGS) $(FCITX_CFLAGS) $(CXXFLAGS) -std=c++20 -Wall -Wextra -Werror -fPIC -shared -Wl,-z,defs -o $@ $< $(LDFLAGS) $(FCITX_LIBS) -ldl

check: all
	$(PYTHON) -B tests/native_integration.py
	$(PYTHON) -B -m unittest discover -s tests -p 'test_*.py'

check-wayland:
	tests/wayland.sh

check-live:
	$(PYTHON) -B tools/install.py --check

clean:
	rm -rf build
