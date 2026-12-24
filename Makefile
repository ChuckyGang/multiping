# multiping - see multiping.c for details
CC      ?= cc
CFLAGS  ?= -O2 -Wall -Wextra
MINGW   ?= x86_64-w64-mingw32-gcc

all: multiping

multiping: multiping.c
	$(CC) $(CFLAGS) -o $@ multiping.c -lpthread -lm

# Windows cross-build (apt install mingw-w64). Static: one .exe, nothing else needed.
multiping.exe: multiping.c
	$(MINGW) $(CFLAGS) -static -o $@ multiping.c -liphlpapi -lws2_32

windows: multiping.exe

# native macOS build: cc -O2 -o multiping multiping.c  (same as "all")

clean:
	rm -f multiping multiping.exe

.PHONY: all windows clean

amiga:
	$(MAKE) -C amiga

.PHONY: amiga

# The archive, from what is already built (does not compile anything).
LHA ?= amiga/out/multiping.lha
lha:
	@python3 support/make_lha.py $(LHA) multiping/multiping:amiga/out/multiping multiping/multiping.info:amiga/multiping.info multiping/README.md:README.md

# Both files for Aminet. The version comes from the source.
aminet: amiga
	@mkdir -p amiga/out/aminet
	@$(MAKE) --no-print-directory lha LHA=amiga/out/aminet/multiping.lha
	@v=$$(sed -n 's/^#define VERSION *"\(.*\)".*/\1/p' amiga/src/main.c); \
	  test -n "$$v" && sed "s/@VERSION@/$$v/" support/aminet/multiping.readme >amiga/out/aminet/multiping.readme

.PHONY: lha aminet
