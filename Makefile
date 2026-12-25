BABELDOC_PYTHON ?= $(or $(wildcard $(HOME)/.local/share/uv/tools/babeldoc/bin/python),python3)

.PHONY: all ko
all: ko

ko: main.pdf
	"$(BABELDOC_PYTHON)" make_korean.py

main.pdf: main.tex refs.bib acl.sty acl_natbib.bst mixed_contrasts.tex $(wildcard generated/*.tex generated/*.pdf)
	tectonic --reruns 4 main.tex
